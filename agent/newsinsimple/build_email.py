"""Render an issue's images and both emails (make build).

    python -m newsinsimple.build_email [--slug YYYY-MM-DD] [--sector ID] [--open]

Reads data/<sector>/output/<slug>/content.json (default: the latest draft), draws the cards,
meme and logo (cards.py), then renders agent/templates/email_<lang>.html.j2 into
email_ar.html and email_en.html. Links follow the site's sector paths: images under
SITE_URL/issues/<sector>/<slug>/, the web version at SITE_URL/<lang>/<sector>/issues/<slug>, the
puzzle at SITE_URL/<lang>/<sector>/mishwar/<slug>, and the font from SITE_URL/fonts/.
{{unsubscribe_url}} is left in place for the sender to fill per subscriber.

Also writes preview_<lang>.html, the same email with local image paths, for make preview.
Fails if an email is over 100 KB or an image has no alt text.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape

from newsinsimple import photos
from newsinsimple.brand import FONT_STACK, Brand, BrandError, load_brand
from newsinsimple.cards import LANGS, CardError, build_images, card_facts, card_path, existing_card
from newsinsimple.config import REPO_ROOT, load_settings
from newsinsimple.sector import Sector, SectorError, load_active

TEMPLATES_DIR = REPO_ROOT / "agent" / "templates"
MAX_EMAIL_BYTES = 100 * 1024
PLACEHOLDER_SITE = "https://SITE_URL.invalid"  # used when SITE_URL is empty; never send it
UNSUBSCRIBE_TOKEN = "{{unsubscribe_url}}"
# IBM Plex Sans Arabic as WOFF2, served by the site (site/public/fonts/).
FONT_FACES = {
    400: "IBMPlexSansArabic-Regular.woff2",
    600: "IBMPlexSansArabic-SemiBold.woff2",
    700: "IBMPlexSansArabic-Bold.woff2",
}


class BuildError(RuntimeError):
    """The emails could not be built or failed a check."""


# ---------- finding the issue ----------


_SLUG = re.compile(r"\d{4}-\d{2}-\d{2}")


def draft_slugs(output_dir: Path) -> list[str]:
    """The issue drafts in an output folder, oldest first. Only folders named YYYY-MM-DD count:
    a copy such as 2026-12-13-rehearsal is never taken for an issue."""
    return sorted(
        p.parent.name for p in output_dir.glob("*/content.json") if _SLUG.fullmatch(p.parent.name)
    )


def latest_slug(output_dir: Path) -> str:
    slugs = draft_slugs(output_dir)
    if not slugs:
        raise FileNotFoundError(f"No draft in {output_dir}. Run make draft first.")
    return slugs[-1]


def load_issue(sector_id: str | None, slug: str | None) -> tuple[Sector, Path, dict[str, Any]]:
    sector = load_active(sector_id)
    slug = slug or latest_slug(sector.output_dir)
    out_dir = sector.output_dir / slug
    path = out_dir / "content.json"
    if not path.exists():
        raise FileNotFoundError(f"{path} not found")
    return sector, out_dir, json.loads(path.read_text(encoding="utf-8"))


# ---------- rendering ----------


MONTHS = {
    "ar": "يناير فبراير مارس أبريل مايو يونيو يوليو أغسطس سبتمبر أكتوبر نوفمبر ديسمبر".split(),
    "en": (
        "January February March April May June July August September October November December"
    ).split(),
}


def longdate(slug: str, lang: str) -> str:
    """'2026-12-06' as '6 ديسمبر 2026' or '6 December 2026'."""
    year, month, day = (int(x) for x in slug.split("-"))
    return f"{day} {MONTHS[lang][month - 1]} {year}"


def environment() -> Environment:
    env = Environment(
        loader=FileSystemLoader(TEMPLATES_DIR),
        autoescape=select_autoescape(["html", "j2"]),
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.filters["longdate"] = longdate
    return env


def image_base(site_url: str, sector_id: str, slug: str) -> str:
    """Where an issue's images are published: SITE_URL/issues/<sector>/<slug>."""
    return f"{site_url}/issues/{sector_id}/{slug}"


def page_url(site_url: str, lang: str, sector_id: str, page: str, slug: str) -> str:
    """SITE_URL/<lang>/<sector>/<page>/<slug>, page being issues or mishwar."""
    return f"{site_url}/{lang}/{sector_id}/{page}/{slug}"


def context(
    content: dict[str, Any],
    lang: str,
    brand: Brand,
    site_url: str,
    image_base: str,
    sector_id: str,
    out_dir: Path | None = None,
) -> dict[str, Any]:
    """Template values for one language. image_base is where the issue's images live; out_dir
    (the draft folder) tells which cards are photo cards (.jpg) and gives their photo credits."""
    slug = content["slug"]
    edition = content[lang]
    meme = edition["meme"]
    facts = card_facts(content, brand)
    stories = []
    for s in edition["stories"]:
        n = int(s["position"])
        card = existing_card(out_dir, n, lang) if out_dir else card_path(Path(), n, lang)
        pick = photos.chosen(out_dir, s) if out_dir else None
        stories.append(
            {
                **s,
                "image": f"{image_base}/cards/{card.name}",
                "card_alt": facts[(n, lang)].alt,
                "photo": pick[1] if pick else None,
                "photo_credit": pick[1][f"credit_{lang}"] if pick else "",
            }
        )
    return {
        "lang": lang,
        "dir": "rtl" if lang == "ar" else "ltr",
        "slug": slug,
        "number": content["issue_number"],
        "name": edition["newsletter_name"],
        "intro": edition["intro"],
        # Set on the Ready to send page; empty means the default (kit.subject_line, ...).
        "subject": edition.get("subject") or "",
        "preview": edition.get("preview") or "",
        "footer": edition.get("footer") or "",
        "stories": stories,
        "meme": {**meme, "image": f"{image_base}/meme_{lang}.png"},
        "logo": f"{image_base}/logo_{lang}.png",
        "puzzle": {
            "name": brand.puzzle_text("name", lang),
            "teaser": brand.puzzle_text("teaser", lang),
            "button": brand.puzzle_text("button", lang),
            "url": page_url(site_url, lang, sector_id, "mishwar", slug),
            "image": None,  # copy kit: the puzzle image, shown instead of the button
            "solution": None,  # copy kit: {"image", "number"} of last week's puzzle, solved
        },
        "web_url": page_url(site_url, lang, sector_id, "issues", slug),
        "font_faces": [
            {"weight": w, "url": f"{site_url}/fonts/{name}"} for w, name in FONT_FACES.items()
        ]
        if site_url
        else [],
        "unsubscribe_url": UNSUBSCRIBE_TOKEN,
        "c": {
            "primary": brand.primary,
            "background": brand.background,
            "text": brand.text,
            "accent": brand.accent,
        },
        "font": FONT_STACK,
    }


def render_email(env: Environment, ctx: dict[str, Any]) -> str:
    return env.get_template(f"email_{ctx['lang']}.html.j2").render(**ctx)


# ---------- checks ----------


class _Images(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.missing_alt: list[str] = []
        self.count = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "img":
            return
        self.count += 1
        a = dict(attrs)
        if not (a.get("alt") or "").strip():
            self.missing_alt.append(a.get("src") or "?")


def email_problems(html: str, lang: str, unsubscribe: str = UNSUBSCRIBE_TOKEN) -> list[str]:
    """Every rule the email breaks; empty means it passes."""
    problems = []
    size = len(html.encode("utf-8"))
    if size > MAX_EMAIL_BYTES:
        problems.append(f"email_{lang}.html is {size / 1024:.1f} KB (max 100 KB)")
    parser = _Images()
    parser.feed(html)
    problems += [f"email_{lang}.html: image without alt text: {src}" for src in parser.missing_alt]
    if unsubscribe not in html:
        problems.append(f"email_{lang}.html has no {unsubscribe} link")
    want = 'dir="rtl" lang="ar"' if lang == "ar" else 'dir="ltr" lang="en"'
    if want not in html:
        problems.append(f"email_{lang}.html: <html> must have {want}")
    return problems


# ---------- the build ----------


def build(sector: Sector, out_dir: Path, content: dict[str, Any], site_url: str) -> list[Path]:
    """Images, both emails and both previews. Raises BuildError if a check fails."""
    brand = load_brand(sector.pack_dir)
    written = build_images(content, sector.pack_dir, brand, out_dir)
    env = environment()
    base = image_base(site_url, sector.id, content["slug"])
    problems: list[str] = []
    for lang in LANGS:
        html = render_email(env, context(content, lang, brand, site_url, base, sector.id, out_dir))
        problems += email_problems(html, lang)
        path = out_dir / f"email_{lang}.html"
        path.write_text(html, encoding="utf-8")
        preview = render_email(
            env, context(content, lang, brand, site_url, ".", sector.id, out_dir)
        )
        (out_dir / f"preview_{lang}.html").write_text(preview, encoding="utf-8")
        written += [path, out_dir / f"preview_{lang}.html"]
    if problems:
        raise BuildError("\n".join(f"  - {p}" for p in problems))
    return written


def open_previews(out_dir: Path) -> None:
    for lang in LANGS:
        path = out_dir / f"preview_{lang}.html"
        opener = "open" if sys.platform == "darwin" else "xdg-open"
        subprocess.run([opener, str(path)], check=False)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--slug", help="issue slug YYYY-MM-DD (default: the latest draft)")
    ap.add_argument("--sector", help="sector id (default: SECTOR from .env)")
    ap.add_argument("--open", action="store_true", help="open both previews in the browser")
    args = ap.parse_args(argv)
    try:
        sector, out_dir, content = load_issue(args.sector, args.slug)
        site_url = load_settings().site_url
        if not site_url:
            site_url = PLACEHOLDER_SITE
            print(f"WARNING SITE_URL is empty in .env: links use {PLACEHOLDER_SITE}. Do not send.")
        print(f"Building {sector.id} issue {content['slug']} in {out_dir}")
        for p in build(sector, out_dir, content, site_url):
            print(f"  {p.stat().st_size / 1024:>6.1f} KB  {p.relative_to(out_dir)}")
    except BuildError as e:
        print(f"FAIL email checks:\n{e}", file=sys.stderr)
        return 1
    except (CardError, BrandError, SectorError, FileNotFoundError) as e:
        print(f"ERROR {e}", file=sys.stderr)
        return 1
    print("Build OK: both emails under 100 KB, every image has alt text.")
    if args.open:
        open_previews(out_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
