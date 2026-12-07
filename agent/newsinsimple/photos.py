"""Story photos from sources that allow reuse (make photos; also the last step of make draft).

    python -m newsinsimple.photos [--slug YYYY-MM-DD] [--sector ID] [--story N]
    python -m newsinsimple.photos --check-press [--sector ID]     # make photos-check

For each story the model names its main subject in English (prompts/photo_subject.txt), then:
  a) Wikimedia Commons (free API, no key): only CC0, public domain, CC BY or CC BY-SA files,
     at least 1200 px wide and landscape; real photos (JPEG) first. Before a file is saved the
     model reads its title, description and categories and says whether it shows the subject
     (prompts/photo_relevance.txt); the no's are dropped.
  b) the brand's official press site from the sector pack's press_sites.yaml, when Commons
     gave fewer than 3: the image a press release page shows (editorial use, "Photo: <brand>").
The photo of the news article itself is never used: nothing is taken from the story's own
website (its page, its og:image or any image on it).

Up to 3 candidates per story are saved in data/<sector>/output/<slug>/photos/: <n>_<i>.jpg and
photos.json (subject, candidates with source URL, author, licence and credit lines in Arabic
and English, and the chosen one). The first candidate is chosen by default; the review app can
pick another or "no photo". The cards use the chosen photo (cards.py); with none, the plain card.

When the subject is a brand or a model, the brand's logo from Commons is offered as one extra
candidate (<n>_logo.png): an SVG or PNG whose title names the brand, in a "logos" category,
public domain (PD textlogo; a trademark note is fine), CC0, CC BY or CC BY-SA, checked by the
model (prompts/logo_relevance.txt). Commons renders SVGs as PNG. It makes a logo card.
"""

from __future__ import annotations

import argparse
import html
import io
import json
import logging
import re
import sys
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus, urljoin, urlparse

import httpx
import yaml
from PIL import Image

from newsinsimple.config import load_settings
from newsinsimple.failcache import cached_client
from newsinsimple.ollama import LLM, InvalidReply, Ollama, ask_json, load_prompt, render
from newsinsimple.sector import Sector, SectorError, load_active

log = logging.getLogger("photos")

PHOTOS_FILE = "photos.json"
MAX_CANDIDATES = 3
MIN_WIDTH = 1200
SAVE_WIDTH = 1600  # photos are stored at most this wide
COMMONS_API = "https://commons.wikimedia.org/w/api.php"
# A plain client name (Wikimedia asks for one); no personal details.
USER_AGENT = "NewsInSimple/0.1 (weekly newsletter; photo search for reusable images)"
BROWSER_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/537.36 (KHTML, like Gecko)"
PRESS_PAGES = 4  # release pages read per press site
MAX_CHECKS = 10  # Commons files the model checks per story before giving up
LOGO_CHECKS = 8
LOGO_WIDTH = 1000  # logos are rendered and stored this wide
LOGO_MIN_WIDTH = 300  # a bitmap logo narrower than this is too blurry for a card
SUBJECT_SCHEMA = {
    "type": "object",
    "properties": {
        "subject": {"type": "string"},
        "brand": {"type": "string"},
        "company": {"type": "string"},
        "country": {"type": "string"},
    },
    "required": ["subject", "brand", "company", "country"],
}
ANSWER_SCHEMA = {
    "type": "object",
    "properties": {"answer": {"type": "string", "enum": ["yes", "no"]}},
    "required": ["answer"],
}

# Commons licence codes we accept (extmetadata "License"): CC0, public domain, CC BY, CC BY-SA.
FREE_LICENCE = re.compile(r"^(cc0|pd\b.*|public ?domain|cc-by(-sa)?-\d.*)$", re.I)
COMMONS_WORDS = {"ar": "عبر ويكيميديا كومنز", "en": "via Wikimedia Commons"}
PHOTO_WORD = {"ar": "صورة", "en": "Photo"}
LOGO_WORD = {"ar": "شعار", "en": "Logo"}
PUBLIC_DOMAIN = {"ar": "ملكية عامة", "en": "public domain"}


@dataclass(frozen=True)
class Subject:
    subject: str  # the photo search phrase
    brand: str = ""  # a press_sites.yaml brand, or ""
    company: str = ""  # the brand behind a brand or model subject (for its logo), or ""
    country: str = ""
    years: tuple[int, ...] = ()  # model years the story names (brand or model subjects only)


@dataclass
class Candidate:
    file: str  # file name in the photos/ folder
    origin: str  # "commons" or "press"
    source_url: str  # the page the photo comes from (Commons file page or press release)
    image_url: str
    author: str
    licence: str
    licence_url: str
    credit_ar: str
    credit_en: str
    width: int
    height: int
    kind: str = "photo"  # "photo" or "logo"
    title: str = ""
    older_generation: bool = False  # its title/categories show only years before the story's


@dataclass(frozen=True)
class PressSite:
    brand: str
    name_ar: str
    newsroom: str
    search: str = ""
    aliases: tuple[str, ...] = ()

    def names(self) -> list[str]:
        return [self.brand, *self.aliases]


class PhotoError(RuntimeError):
    """A photo could not be fetched or is not usable."""


# ---------- photos.json ----------


def photos_path(out_dir: Path) -> Path:
    return out_dir / "photos" / PHOTOS_FILE


def load_photos(out_dir: Path) -> dict[str, Any]:
    path = photos_path(out_dir)
    return json.loads(path.read_text("utf-8")) if path.exists() else {"stories": {}}


def save_photos(out_dir: Path, data: dict[str, Any]) -> None:
    path = photos_path(out_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def chosen(out_dir: Path, story: dict[str, Any]) -> tuple[Path, dict[str, str]] | None:
    """The photo chosen for a story and its candidate record, or None (use the plain card).
    Ignored when the story changed since the photos were found (another source URL)."""
    entry = load_photos(out_dir).get("stories", {}).get(str(story["position"]))
    if not entry or entry.get("story_url") != story.get("source_url"):
        return None
    index = entry.get("chosen")
    if index is None or not 0 <= index < len(entry.get("candidates", [])):
        return None
    cand = entry["candidates"][index]
    path = photos_path(out_dir).parent / cand["file"]
    return (path, cand) if path.exists() else None


# ---------- credits ----------


def credit_lines(
    origin: str, author: str, licence: str, brand_ar: str = "", kind: str = "photo"
) -> dict[str, str]:
    """Ready-to-print credit lines in both languages."""
    word = LOGO_WORD if kind == "logo" else PHOTO_WORD
    if origin == "press":
        return {
            "ar": f"{PHOTO_WORD['ar']}: {brand_ar or author}",
            "en": f"{PHOTO_WORD['en']}: {author}",
        }
    public = licence.lower() in {"cc0", "public domain"} or licence.lower().startswith("pd")
    out = {}
    for lang, sep in (("ar", "، "), ("en", ", ")):
        lic = PUBLIC_DOMAIN[lang] if public else licence
        who = f"{author}{sep}" if author else ""
        out[lang] = f"{word[lang]}: {who}{lic}{sep}{COMMONS_WORDS[lang]}"
    return out


# ---------- the subject ----------


def ask_subject(llm: LLM, sector: Sector, story_en: dict[str, Any], brands: list[str]) -> Subject:
    """The photo subject of one story; brand "" when it is not a press-site brand."""
    template = load_prompt("photo_subject.txt", sector)
    prompt = render(
        template,
        headline=story_en["headline"],
        body=story_en["body"],
        press_brands=", ".join(brands) or "(none)",
    )

    def validate(d: dict[str, Any]) -> Subject:
        subject = " ".join(str(d["subject"]).split())
        if not 1 <= len(subject.split()) <= 6:
            raise InvalidReply(f"subject must be 1 to 6 words: {subject!r}")
        brand = str(d.get("brand") or "").strip()
        company = " ".join(str(d.get("company") or "").split())
        if len(company.split()) > 4:
            company = ""
        country = " ".join(str(d.get("country") or "").split())
        return Subject(subject, brand if brand in brands else "", company, country)

    return ask_json(llm, prompt, SUBJECT_SCHEMA, validate)


def shows_subject(
    llm: LLM, sector: Sector, prompt_name: str, headline: str, subj: Subject, item: dict[str, Any]
) -> bool:
    """The model's yes/no: does this Commons file show the subject (or is it the logo)?"""
    prompt = render(
        load_prompt(prompt_name, sector),
        headline=headline,
        subject=subj.subject,
        company=subj.company,
        country=subj.country or "(none)",
        title=item["title"],
        author=item.get("author") or "(none)",
        description=item["description"] or "(none)",
        categories=item["categories"] or "(none)",
    )
    return ask_json(llm, prompt, ANSWER_SCHEMA, lambda d: d["answer"] == "yes")


# ---------- downloading ----------


def host(url: str) -> str:
    h = urlparse(url).netloc.lower()
    return h[4:] if h.startswith("www.") else h


def same_site(a: str, b: str) -> bool:
    """True when two URLs are on the same site (a.example.com and example.com count)."""
    ha, hb = host(a), host(b)
    return bool(ha and hb) and (ha == hb or ha.endswith("." + hb) or hb.endswith("." + ha))


def fetch_image(
    client: httpx.Client, url: str, headers: dict[str, str] | None = None
) -> Image.Image:
    r = client.get(url, follow_redirects=True, timeout=30, headers=headers)
    r.raise_for_status()
    try:
        img = Image.open(io.BytesIO(r.content))
        img.load()
    except OSError as e:
        raise PhotoError(f"not an image: {url}") from e
    return img


def download_logo(client: httpx.Client, url: str, path: Path) -> tuple[int, int]:
    """Fetch a logo (Commons renders SVGs as PNG), keep its transparency, save it as PNG."""
    img = fetch_image(client, url).convert("RGBA")
    w, h = img.size
    if w < LOGO_MIN_WIDTH:
        raise PhotoError(f"logo {w}x{h} is too small: {url}")
    if w > LOGO_WIDTH:
        img = img.resize((LOGO_WIDTH, max(1, round(h * LOGO_WIDTH / w))), Image.Resampling.LANCZOS)
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, "PNG", optimize=True)
    return img.size


def download(
    client: httpx.Client, url: str, path: Path, headers: dict[str, str] | None = None
) -> tuple[int, int]:
    """Fetch an image, check it is landscape and wide enough, save it as JPEG."""
    img = fetch_image(client, url, headers)
    w, h = img.size
    if w < MIN_WIDTH or w <= h:
        raise PhotoError(f"{w}x{h} is too small or not landscape: {url}")
    img = img.convert("RGB")
    if w > SAVE_WIDTH:
        img = img.resize((SAVE_WIDTH, round(h * SAVE_WIDTH / w)), Image.Resampling.LANCZOS)
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, "JPEG", quality=88, optimize=True)
    return img.size


# ---------- a) Wikimedia Commons ----------


def _plain(value: str) -> str:
    """Commons metadata is HTML: tags out, entities decoded, spaces collapsed."""
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", value or "")).split())


# Short country names in subjects, and how Commons titles and categories spell them out.
COUNTRY_NAMES = {
    "uae": "united arab emirates",
    "ksa": "saudi arabia",
    "usa": "united states",
    "us": "united states",
    "uk": "united kingdom",
}


def _stem(word: str) -> str:
    """A rough singular, so "bridges" matches "bridge"."""
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def tokens(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", text.lower())
    return {_stem(w) for w in words if len(w) > 1}


def mentions_all(subject: str, text: str) -> bool:
    """Every word of the subject is in the text (country short names may be spelled out)."""
    have = tokens(text)
    low = text.lower()
    for word in tokens(subject):
        full = COUNTRY_NAMES.get(word)
        if word not in have and not (full and full in low):
            return False
    return True


def commons_licence(meta: dict[str, Any], logo: bool = False) -> tuple[str, str] | None:
    """(licence name, licence URL) when the file's licence is one we accept, else None.
    Any extra restriction rules a photo out; a logo may carry a trademark note only."""
    code = _plain(meta.get("License", {}).get("value", ""))
    short = _plain(meta.get("LicenseShortName", {}).get("value", ""))
    if re.search(r"\b(nc|nd)\b|non-?commercial|no ?deriv", f"{code} {short}", re.I):
        return None
    if not (FREE_LICENCE.match(code) or FREE_LICENCE.match(short)):
        return None
    restrictions = {
        r.strip().lower()
        for r in _plain(meta.get("Restrictions", {}).get("value", "")).split("|")
        if r.strip()
    }
    if restrictions - ({"trademarked"} if logo else set()):
        return None  # restrictions on top of the licence
    return short or code, _plain(meta.get("LicenseUrl", {}).get("value", ""))


def _commons_item(page: dict[str, Any], lic: tuple[str, str], author: str) -> dict[str, Any]:
    info = (page.get("imageinfo") or [{}])[0]
    meta = info.get("extmetadata", {})
    return {
        "source_url": info.get("descriptionurl", ""),
        "image_url": info.get("thumburl") or info.get("url", ""),
        "author": author,
        "licence": lic[0],
        "licence_url": lic[1],
        "title": page.get("title", "").removeprefix("File:"),
        "description": _plain(meta.get("ImageDescription", {}).get("value", ""))[:500],
        "categories": ", ".join(_plain(meta.get("Categories", {}).get("value", "")).split("|"))[
            :500
        ],
    }


def _commons_pages(client: httpx.Client, search: str, limit: int, width: int) -> list[dict]:
    params = {
        "action": "query",
        "format": "json",
        "formatversion": "2",
        "generator": "search",
        "gsrsearch": search,
        "gsrnamespace": "6",
        "gsrlimit": str(limit),
        "prop": "imageinfo",
        "iiprop": "url|size|mime|extmetadata",
        "iiurlwidth": str(width),
    }
    r = client.get(COMMONS_API, params=params, timeout=30)
    r.raise_for_status()
    try:
        pages = r.json().get("query", {}).get("pages", [])
    except ValueError as e:  # Commons sometimes answers a busy client with an HTML page
        raise httpx.DecodingError(f"Commons gave no JSON: {e}") from e
    return sorted(pages, key=lambda p: p.get("index", 0))


def _author(meta: dict[str, Any], lic: tuple[str, str]) -> str | None:
    """The name to credit; None when a CC BY file has none (it needs one)."""
    author = _plain(meta.get("Artist", {}).get("value", ""))[:60]
    public = lic[0].lower() in {"cc0", "public domain"} or lic[0].lower().startswith("pd")
    return author if author or public else None


def commons_logos(client: httpx.Client, company: str, limit: int = 20) -> list[dict[str, Any]]:
    """Logo files for a brand: an SVG or PNG titled with the brand and "logo", in a category
    of logos, with a licence we accept. Best first: SVG, then Commons' own search order."""
    found = []
    for page in _commons_pages(
        client, f'intitle:"{company}" intitle:logo filetype:drawing', limit, LOGO_WIDTH
    ):
        info = (page.get("imageinfo") or [{}])[0]
        meta = info.get("extmetadata", {})
        title = page.get("title", "").removeprefix("File:").rsplit(".", 1)[0]
        categories = _plain(meta.get("Categories", {}).get("value", "")).split("|")
        if info.get("mime") not in {"image/svg+xml", "image/png"} or not mentions_all(
            company, title
        ):
            continue
        if not any("logo" in c.lower() for c in categories):
            continue
        lic = commons_licence(meta, logo=True)
        if not lic or (author := _author(meta, lic)) is None:
            continue
        if info.get("mime") == "image/png" and info.get("width", 0) < LOGO_MIN_WIDTH:
            continue
        item = _commons_item(page, lic, author)
        item["rank"] = (info.get("mime") != "image/svg+xml", page.get("index", 0))
        found.append(item)
    return sorted(found, key=lambda f: f["rank"])


YEAR = re.compile(r"(?<!\d)(19[5-9]\d|20\d\d)(?!\d)")
CURRENT, UNKNOWN, OLDER = 0, 1, 2  # how a photo's years compare with the story's model years


def story_years(story_en: dict[str, Any]) -> tuple[int, ...]:
    """The years a story names (model years in a story about a brand or model)."""
    text = f"{story_en.get('headline', '')} {story_en.get('body', '')}"
    return tuple(sorted({int(y) for y in YEAR.findall(text)}))


def photo_years(title: str, categories: list[str]) -> set[int]:
    """The years a Commons file shows: from its title, else from its categories."""
    years = {int(y) for y in YEAR.findall(title)}
    return years or {int(y) for c in categories for y in YEAR.findall(c)}


def generation(years: set[int], wanted: tuple[int, ...]) -> int:
    """CURRENT when the photo shows one of the story's years or a later one, OLDER when it
    shows only earlier years, UNKNOWN when either side names no year."""
    if not wanted or not years:
        return UNKNOWN
    return CURRENT if max(years) >= min(wanted) else OLDER


def commons_search(
    client: httpx.Client, subject: str, limit: int = 30, years: tuple[int, ...] = ()
) -> list[dict[str, Any]]:
    """Commons files for a subject: free licence, >= MIN_WIDTH, landscape, and a title or one
    category naming every word of the subject. Best first: when the story names model years,
    photos showing one of them or a later year, then photos with no year, then older ones
    (kept, marked older_generation); then subject in the title, JPEG photos, search rank."""
    search = f"{subject} filetype:bitmap filew:>{MIN_WIDTH - 1}"
    found = []
    for page in _commons_pages(client, search, limit, SAVE_WIDTH):
        info = (page.get("imageinfo") or [{}])[0]
        meta = info.get("extmetadata", {})
        lic = commons_licence(meta)
        w, h = info.get("width", 0), info.get("height", 0)
        if not lic or w < MIN_WIDTH or w <= h:
            continue
        # Title and categories only: free-text descriptions mention too much (a photo of one
        # thing often describes the place next to it).
        title = page.get("title", "").removeprefix("File:").rsplit(".", 1)[0].replace("_", " ")
        # All the words in one place: the title, or one category ("Bridges in the United Arab
        # Emirates"), so a place from one category and a thing from the title don't add up.
        categories = _plain(meta.get("Categories", {}).get("value", "")).split("|")
        if not any(mentions_all(subject, field) for field in [title, *categories]):
            continue
        in_title = mentions_all(subject, title)
        if (author := _author(meta, lic)) is None:
            continue  # CC BY needs a name to credit
        item = _commons_item(page, lic, author)
        gen = generation(photo_years(title, categories), years)
        item["older_generation"] = gen == OLDER
        item["rank"] = (gen, not in_title, info.get("mime") != "image/jpeg", page.get("index", 0))
        found.append(item)
    return sorted(found, key=lambda f: f["rank"])


# ---------- b) press sites ----------


def load_press_sites(pack_dir: Path) -> list[PressSite]:
    path = pack_dir / "press_sites.yaml"
    if not path.exists():
        return []
    raw = yaml.safe_load(path.read_text("utf-8")) or {}
    return [
        PressSite(
            brand=str(b["brand"]),
            name_ar=str(b.get("name_ar") or b["brand"]),
            newsroom=str(b["newsroom"]),
            search=str(b.get("search") or ""),
            aliases=tuple(str(a) for a in b.get("aliases") or ()),
        )
        for b in raw.get("brands") or []
    ]


def find_press_site(sites: list[PressSite], brand: str) -> PressSite | None:
    low = brand.lower()
    return next((s for s in sites if low in (n.lower() for n in s.names())), None)


LINK = re.compile(r"<a\b[^>]*\bhref=[\"']([^\"'#]+)[\"'][^>]*>(.*?)</a>", re.I | re.S)
OG_IMAGE = re.compile(
    r"<meta[^>]+(?:property|name)=[\"'](?:og:image|twitter:image)[\"'][^>]*content=[\"']([^\"']+)"
    r"|<meta[^>]+content=[\"']([^\"']+)[\"'][^>]*(?:property|name)=[\"'](?:og:image|twitter:image)",
    re.I,
)


SIZED = re.compile(r"-\d{2,4}x\d{2,4}(?=\.(?:jpe?g|png|webp)$)", re.I)


def full_size(url: str) -> list[str]:
    """The original upload first when the URL is a resized copy ("photo-1000x600.jpg"),
    then the URL itself."""
    path = urlparse(url).path
    bare = SIZED.sub("", path)
    return [url.replace(path, bare), url] if bare != path else [url]


def release_links(page_html: str, base: str, site: PressSite, subject: str) -> list[str]:
    """Links on a press page that look like releases about the subject."""
    words = tokens(subject) - {t for n in site.names() for t in tokens(n)}
    out: list[str] = []
    for href, text in LINK.findall(page_html):
        url = urljoin(base, html.unescape(href)).split("?")[0]
        if not same_site(url, site.newsroom) or url in out:
            continue
        path = urlparse(url).path
        about = tokens(f"{path} {_plain(text)}")
        looks_like_release = path.count("/") >= 2 and path.count("-") >= 2
        if (words and words <= about) or (not words and looks_like_release):
            out.append(url)
    return out[:PRESS_PAGES]


def press_search(client: httpx.Client, site: PressSite, subject: str) -> list[dict[str, Any]]:
    """Images shown by the press site's own release pages about the subject."""
    start = site.search.replace("{query}", quote_plus(subject)) if site.search else site.newsroom
    r = client.get(start, follow_redirects=True, timeout=30, headers={"User-Agent": BROWSER_UA})
    r.raise_for_status()
    found = []
    for page in release_links(r.text, str(r.url), site, subject):
        try:
            p = client.get(
                page, follow_redirects=True, timeout=30, headers={"User-Agent": BROWSER_UA}
            )
            p.raise_for_status()
        except httpx.HTTPError:
            continue
        m = OG_IMAGE.search(p.text)
        if m:
            image = urljoin(str(p.url), html.unescape(m.group(1) or m.group(2)))
            urls = full_size(image)
            found.append({"source_url": str(p.url), "image_url": urls[0], "alternates": urls[1:]})
    return found


# ---------- one story ----------


def find_candidates(
    client: httpx.Client,
    llm: LLM,
    sector: Sector,
    headline: str,
    subj: Subject,
    story_url: str,
    sites: list[PressSite],
    folder: Path,
    position: int,
) -> list[Candidate]:
    """Up to MAX_CANDIDATES photos (Commons first, each checked by the model, then the brand's
    press site), plus the brand's logo as one extra candidate."""
    cands: list[Candidate] = []

    def from_news_site(item: dict[str, Any]) -> bool:
        urls = [item["image_url"], *item.get("alternates", []), item["source_url"]]
        if any(same_site(u, story_url) for u in urls):
            log.info("  skip (the news article's own site): %s", item["image_url"])
            return True
        return False

    def add(origin: str, item: dict[str, Any], author: str, licence: str, credits: dict) -> None:
        if from_news_site(item):
            return
        name = f"{position}_{len(cands) + 1}.jpg"
        for url in [item["image_url"], *item.get("alternates", [])]:
            try:
                # Press image hosts want a browser and the release page they belong to.
                headers = (
                    {"User-Agent": BROWSER_UA, "Referer": item["source_url"]}
                    if origin == "press"
                    else None
                )
                w, h = download(client, url, folder / name, headers)
                break
            except (httpx.HTTPError, PhotoError) as e:
                log.info("  skip %s", e)
        else:
            return
        cands.append(
            Candidate(file=name, origin=origin, source_url=item["source_url"], image_url=url,
                      author=author, licence=licence, licence_url=item.get("licence_url", ""),
                      credit_ar=credits["ar"], credit_en=credits["en"], width=w, height=h,
                      title=item.get("title", ""),
                      older_generation=bool(item.get("older_generation")))
        )  # fmt: skip

    try:
        checked = 0
        for item in commons_search(client, subj.subject, years=subj.years):
            if len(cands) >= MAX_CANDIDATES or checked >= MAX_CHECKS:
                break
            checked += 1
            if not shows_subject(llm, sector, "photo_relevance.txt", headline, subj, item):
                log.info("  not about %r: %s", subj.subject, item["title"])
                continue
            add("commons", item, item["author"], item["licence"],
                credit_lines("commons", item["author"], item["licence"]))  # fmt: skip
    except httpx.HTTPError as e:
        log.warning("Commons search failed for %r: %s", subj.subject, e)

    site = find_press_site(sites, subj.brand) if subj.brand else None
    if site and len(cands) < MAX_CANDIDATES:
        try:
            for item in press_search(client, site, subj.subject):
                if len(cands) >= MAX_CANDIDATES:
                    break
                add("press", item, site.brand, "Press image (editorial use)",
                    credit_lines("press", site.brand, "", site.name_ar))  # fmt: skip
        except httpx.HTTPError as e:
            log.warning("Press site %s failed: %s", site.newsroom, e)

    if subj.company:
        logo = find_logo(client, llm, sector, headline, subj, folder, position)
        if logo:
            cands.append(logo)
    return cands


def find_logo(
    client: httpx.Client,
    llm: LLM,
    sector: Sector,
    headline: str,
    subj: Subject,
    folder: Path,
    position: int,
) -> Candidate | None:
    """The brand's logo from Commons, checked by the model, saved as <n>_logo.png."""
    try:
        items = commons_logos(client, subj.company)
    except httpx.HTTPError as e:
        log.warning("Commons logo search failed for %r: %s", subj.company, e)
        return None
    for item in items[:LOGO_CHECKS]:
        if not shows_subject(llm, sector, "logo_relevance.txt", headline, subj, item):
            log.info("  not the %s logo: %s", subj.company, item["title"])
            continue
        name = f"{position}_logo.png"
        try:
            w, h = download_logo(client, item["image_url"], folder / name)
        except (httpx.HTTPError, PhotoError) as e:
            log.info("  skip %s", e)
            continue
        credits = credit_lines("commons", item["author"], item["licence"], kind="logo")
        return Candidate(file=name, origin="commons", source_url=item["source_url"],
                         image_url=item["image_url"], author=item["author"],
                         licence=item["licence"], licence_url=item["licence_url"],
                         credit_ar=credits["ar"], credit_en=credits["en"], width=w, height=h,
                         kind="logo", title=item["title"])  # fmt: skip
    return None


def run(
    sector: Sector,
    out_dir: Path,
    content: dict[str, Any],
    llm: LLM | None = None,
    client: httpx.Client | None = None,
    only: int | None = None,
    subject: str = "",
) -> dict[str, Any]:
    """Find photos for every story (or only story `only`) and save photos.json. `subject`
    (with `only`, from the review app) replaces the search phrase the model chose."""
    llm = llm or Ollama(load_settings())
    client = client or cached_client(sector.data_dir, headers={"User-Agent": USER_AGENT})
    sites = load_press_sites(sector.pack_dir)
    brands = sorted({n for s in sites for n in s.names()})
    data = load_photos(out_dir)
    folder = photos_path(out_dir).parent
    for story in content["en"]["stories"]:
        n = int(story["position"])
        if only is not None and n != only:
            continue
        for old in [*folder.glob(f"{n}_*.jpg"), *folder.glob(f"{n}_logo.png")]:
            old.unlink()
        subj = ask_subject(llm, sector, story, brands)
        if subject.strip() and only is not None:
            subj = replace(subj, subject=" ".join(subject.split()))
        site = find_press_site(sites, subj.brand) if subj.brand else None
        years = story_years(story) if subj.company else ()
        subj = Subject(subj.subject, site.brand if site else "", subj.company, subj.country, years)
        log.info("Story %d: subject %r, brand %r, company %r, country %r, years %s",
                 n, subj.subject, subj.brand, subj.company, subj.country, list(years))  # fmt: skip
        cands = find_candidates(client, llm, sector, story["headline"], subj,
                                story["source_url"], sites, folder, n)  # fmt: skip
        data["stories"][str(n)] = {
            "subject": subj.subject,
            "brand": subj.brand,
            "company": subj.company,
            "country": subj.country,
            "model_years": list(subj.years),
            "story_url": story["source_url"],
            "candidates": [asdict(c) for c in cands],
            "chosen": 0 if cands else None,
        }
        save_photos(out_dir, data)
    return data


def check_press(sector: Sector, client: httpx.Client | None = None) -> list[tuple[str, str]]:
    """Each press site and whether a script can read it: OK, or the problem."""
    client = client or httpx.Client(headers={"User-Agent": BROWSER_UA})
    out = []
    for site in load_press_sites(sector.pack_dir):
        try:
            r = client.get(site.newsroom, follow_redirects=True, timeout=20)
            links = len(release_links(r.text, str(r.url), site, ""))
            if r.status_code != 200:
                status = f"HTTP {r.status_code}"
            else:
                status = "OK" if links else "no release links (JavaScript site?)"
        except httpx.HTTPError as e:
            status = f"unreachable ({e.__class__.__name__})"
        out.append((site.brand, status))
    return out


def print_candidates(data: dict[str, Any]) -> None:
    for n, entry in sorted(data["stories"].items()):
        brand = f", brand {entry['brand']}" if entry["brand"] else ""
        print(f"\nStory {n}: subject {entry['subject']!r}{brand}")
        if not entry["candidates"]:
            print("  no photo found: the card stays plain")
        for i, c in enumerate(entry["candidates"]):
            mark = "*" if entry["chosen"] == i else " "
            size = f"{c['width']}x{c['height']}"
            kind = " LOGO" if c.get("kind") == "logo" else ""
            kind += " OLDER GENERATION" if c.get("older_generation") else ""
            print(f" {mark}{i + 1}. {c['file']}  {size}  {c['origin']}{kind}  {c['licence']}")
            print(f"     {c['source_url']}")
            print(f"     {c['credit_en']}  |  {c['credit_ar']}")


def main(argv: list[str] | None = None) -> int:
    from newsinsimple.build_email import load_issue  # local: build_email imports cards

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--slug", help="issue slug YYYY-MM-DD (default: the latest draft)")
    ap.add_argument("--sector", help="sector id (default: SECTOR from .env)")
    ap.add_argument("--story", type=int, help="only this story (1-3)")
    ap.add_argument("--check-press", action="store_true", help="test every press site")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        if args.check_press:
            for brand, status in check_press(load_active(args.sector)):
                print(f"  {'OK  ' if status == 'OK' else 'FAIL'}  {brand:<15} {status}")
            return 0
        sector, out_dir, content = load_issue(args.sector, args.slug)
        data = run(sector, out_dir, content, only=args.story)
    except (SectorError, FileNotFoundError, InvalidReply) as e:
        log.error("%s", e)
        return 1
    except httpx.HTTPError as e:
        log.error("Ollama call failed (%s). Is Ollama running? Try: make doctor", e)
        return 3
    print_candidates(data)
    print(f"\nSaved {photos_path(out_dir)}. Run make build or make kit to redraw the cards.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
