"""Story photos: licence filter, matching, the news-site guard, press sites, credits, cards."""

import io
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from PIL import Image

from newsinsimple import kit, photos
from newsinsimple.brand import load_brand
from newsinsimple.cards import build_images, card_path, existing_card
from newsinsimple.sector import Sector
from tests.test_build import content

NEWS_URL = "https://news.example/2026/recall-story"


def jpeg(w: int = 1600, h: int = 900) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (90, 120, 150)).save(buf, "JPEG")
    return buf.getvalue()


def commons_page(title: str, licence: str = "cc-by-sa-4.0", short: str = "CC BY-SA 4.0", **kw):
    meta = {
        "License": {"value": licence},
        "LicenseShortName": {"value": short},
        "LicenseUrl": {"value": "https://creativecommons.org/licenses/by-sa/4.0"},
        "Artist": {"value": kw.get("artist", '<a href="//x">Jane Doe</a>')},
        "Categories": {"value": kw.get("categories", "")},
        "ImageDescription": {"value": kw.get("description", "")},
        "Restrictions": {"value": kw.get("restrictions", "")},
    }
    name = title.replace(" ", "_")
    return {
        "title": f"File:{name}.jpg",
        "index": kw.get("index", 1),
        "imageinfo": [
            {
                "width": kw.get("width", 4000),
                "height": kw.get("height", 2600),
                "mime": kw.get("mime", "image/jpeg"),
                "thumburl": kw.get("image", f"https://upload.example/{name}.jpg"),
                "descriptionurl": f"https://commons.wikimedia.org/wiki/File:{name}.jpg",
                "extmetadata": meta,
            }
        ],
    }


def client_for(pages: list[dict], extra: dict[str, httpx.Response] | None = None) -> httpx.Client:
    """A fake web: the Commons API answers with `pages`, every other URL with a JPEG unless
    `extra` says otherwise."""
    extra = extra or {}

    def handle(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.startswith(photos.COMMONS_API):
            return httpx.Response(200, json={"query": {"pages": pages}})
        for prefix, response in extra.items():
            if url.startswith(prefix):
                return response
        return httpx.Response(200, content=jpeg())

    return httpx.Client(transport=httpx.MockTransport(handle))


class FakeLLM:
    def __init__(self, replies: list[dict[str, str]]) -> None:
        self.replies = replies
        self.prompts: list[str] = []

    def generate_json(self, prompt: str, schema: dict[str, Any]) -> str:
        self.prompts.append(prompt)
        return json.dumps(self.replies[len(self.prompts) - 1])


# ---------- licences, matching, credits ----------


@pytest.mark.parametrize(
    "code,short,ok",
    [
        ("cc0", "CC0", True),
        ("pd", "Public domain", True),
        ("cc-by-4.0", "CC BY 4.0", True),
        ("cc-by-sa-3.0", "CC BY-SA 3.0", True),
        ("cc-by-nc-4.0", "CC BY-NC 4.0", False),
        ("cc-by-nd-2.0", "CC BY-ND 2.0", False),
        ("gfdl", "GFDL", False),
        ("arr", "All rights reserved", False),
    ],
)
def test_only_free_licences(code: str, short: str, ok: bool) -> None:
    meta = {"License": {"value": code}, "LicenseShortName": {"value": short}}
    assert (photos.commons_licence(meta) is not None) == ok


def test_restrictions_rule_a_file_out() -> None:
    meta = {"License": {"value": "cc0"}, "Restrictions": {"value": "trademarked"}}
    assert photos.commons_licence(meta) is None


def test_matching_needs_every_word_in_one_place() -> None:
    assert photos.mentions_all("UAE fuel station", "Fuel stations in the United Arab Emirates")
    assert photos.mentions_all("Acme Roadster", "2024 Acme Roadster IMG 1")
    assert not photos.mentions_all("Acme Roadster", "2024 Acme Coupe")


def test_commons_search_filters_and_ranks() -> None:
    pages = [
        commons_page("Roadblock near Doha", categories="Qatar|Traffic signs", index=1),  # split
        commons_page("Doha traffic at night", licence="cc-by-nc-4.0", short="CC BY-NC", index=2),
        commons_page("Doha traffic portrait", width=1000, height=1600, index=3),
        commons_page("Doha traffic small", width=900, height=600, index=4),
        commons_page("Street 4", categories="Road traffic in Doha", mime="image/png", index=5),
        commons_page("Doha traffic jam", index=6),
        commons_page("Doha traffic no author", artist="", index=7),
        commons_page("Doha traffic PD", licence="pd", short="Public domain", artist="", index=8),
    ]
    found = photos.commons_search(client_for(pages), "Doha traffic")
    titles = [f["source_url"].rsplit(":", 1)[1] for f in found]
    # Title matches first (JPEG before PNG), then the category match.
    assert titles == ["Doha_traffic_jam.jpg", "Doha_traffic_PD.jpg", "Street_4.jpg"]
    assert found[0]["author"] == "Jane Doe"


def test_credit_lines() -> None:
    by_sa = photos.credit_lines("commons", "Jane Doe", "CC BY-SA 4.0")
    assert by_sa["en"] == "Photo: Jane Doe, CC BY-SA 4.0, via Wikimedia Commons"
    assert by_sa["ar"] == "صورة: Jane Doe، CC BY-SA 4.0، عبر ويكيميديا كومنز"
    pd = photos.credit_lines("commons", "", "Public domain")
    assert pd["en"] == "Photo: public domain, via Wikimedia Commons"
    assert pd["ar"] == "صورة: ملكية عامة، عبر ويكيميديا كومنز"
    press = photos.credit_lines("press", "Hyundai", "", "هيونداي")
    assert press == {"ar": "صورة: هيونداي", "en": "Photo: Hyundai"}


# ---------- finding candidates ----------


def test_never_the_news_articles_own_site(tmp_path: Path) -> None:
    pages = [
        commons_page("Doha traffic one", image="https://cdn.news.example/photo.jpg", index=1),
        commons_page("Doha traffic two", index=2),
    ]
    cands = photos.find_candidates(client_for(pages), "Doha traffic", "", NEWS_URL, [], tmp_path, 2)
    assert [c.image_url for c in cands] == ["https://upload.example/Doha_traffic_two.jpg"]
    assert cands[0].file == "2_1.jpg" and (tmp_path / "2_1.jpg").exists()


def test_small_or_portrait_downloads_are_skipped(tmp_path: Path) -> None:
    pages = [commons_page("Doha traffic", index=1)]
    small = httpx.Response(200, content=jpeg(800, 500))
    client = client_for(pages, {"https://upload.example/": small})
    assert photos.find_candidates(client, "Doha traffic", "", NEWS_URL, [], tmp_path, 1) == []


def test_press_site_fills_up_when_commons_is_short(tmp_path: Path) -> None:
    site = photos.PressSite("Acme", "أكمي", "https://press.acme.example/",
                            "https://press.acme.example/?s={query}")  # fmt: skip
    search = httpx.Response(
        200,
        text='<a href="/releases/acme-roadster-2027-launch">Acme Roadster 2027</a>'
        '<a href="/about">About</a><a href="https://other.example/acme-roadster-x">x</a>',
    )
    release = httpx.Response(
        200, text='<meta property="og:image" content="https://press.acme.example/img/r.jpg">'
    )
    client = client_for(
        [commons_page("Acme Roadster red", index=1)],
        {"https://press.acme.example/?s=": search, "https://press.acme.example/releases/": release},
    )
    cands = photos.find_candidates(client, "Acme Roadster", "Acme", NEWS_URL, [site], tmp_path, 3)
    assert [c.origin for c in cands] == ["commons", "press"]
    press = cands[1]
    assert press.source_url == "https://press.acme.example/releases/acme-roadster-2027-launch"
    assert press.credit_en == "Photo: Acme" and press.credit_ar == "صورة: أكمي"


def test_full_size_tries_the_original_upload_first() -> None:
    url = "https://cdn.example/uploads/2026/03/Model_002-1000x600.jpg"
    assert photos.full_size(url) == ["https://cdn.example/uploads/2026/03/Model_002.jpg", url]
    assert photos.full_size("https://cdn.example/a.jpg") == ["https://cdn.example/a.jpg"]


def test_press_falls_back_to_the_resized_copy(tmp_path: Path) -> None:
    site = photos.PressSite("Acme", "أكمي", "https://press.acme.example/")
    home = httpx.Response(200, text='<a href="/news/acme-roadster-is-here">Acme Roadster</a>')
    release = httpx.Response(
        200, text='<meta content="https://img.acme.example/r-1600x900.jpg" property="og:image">'
    )
    client = client_for(
        [],
        {
            "https://press.acme.example/news/": release,
            "https://press.acme.example/": home,
            "https://img.acme.example/r.jpg": httpx.Response(404),
        },
    )
    cands = photos.find_candidates(client, "Acme Roadster", "Acme", NEWS_URL, [site], tmp_path, 1)
    assert [c.image_url for c in cands] == ["https://img.acme.example/r-1600x900.jpg"]


def test_cars_press_sites_load(cars: Sector) -> None:
    sites = photos.load_press_sites(cars.pack_dir)
    names = {s.brand for s in sites}
    want = "Ford Toyota Hyundai Kia Nissan Lexus BMW Mercedes-Benz Tesla BYD Lucid Ceer Chery"
    assert {*want.split(), "Geely", "MG", "Changan"} <= names
    assert photos.find_press_site(sites, "Mercedes").brand == "Mercedes-Benz"  # an alias


# ---------- the whole step ----------


def draft(sector: Sector) -> tuple[Path, dict]:
    c = content()
    for lang in ("ar", "en"):
        for s in c[lang]["stories"]:
            s["source_url"] = f"{NEWS_URL}/{s['position']}"
    out = sector.output_dir / c["slug"]
    out.mkdir(parents=True)
    (out / "content.json").write_text(json.dumps(c), encoding="utf-8")
    return out, c


def test_run_saves_candidates_and_picks_the_first(cars: Sector) -> None:
    out, c = draft(cars)
    llm = FakeLLM([
        {"subject": "Doha traffic", "brand": ""},
        {"subject": "Nowhere thing", "brand": "NotABrand"},
        {"subject": "Doha traffic", "brand": "Hyundai"},
    ])  # fmt: skip
    pages = [commons_page("Doha traffic jam", index=1), commons_page("Doha traffic two", index=2)]
    data = photos.run(cars, out, c, llm=llm, client=client_for(pages))
    assert "Headline: Story 1 headline here" in llm.prompts[0]
    assert "Hyundai" in llm.prompts[0]  # the press-site brands are offered to the model
    s1, s2, s3 = (data["stories"][k] for k in ("1", "2", "3"))
    assert s1["chosen"] == 0 and len(s1["candidates"]) == 2
    assert s2["brand"] == "" and s2["candidates"] == [] and s2["chosen"] is None
    assert s3["brand"] == "Hyundai"
    saved = json.loads(photos.photos_path(out).read_text("utf-8"))
    assert saved["stories"]["1"]["candidates"][0]["credit_en"].startswith("Photo: Jane Doe")


def test_chosen_is_ignored_when_the_story_changed(cars: Sector) -> None:
    out, c = draft(cars)
    llm = FakeLLM([{"subject": "Doha traffic", "brand": ""}])
    photos.run(cars, out, c, llm=llm, client=client_for([commons_page("Doha traffic")]), only=1)
    story = c["en"]["stories"][0]
    assert photos.chosen(out, story) is not None
    assert photos.chosen(out, {**story, "source_url": "https://other.example/x"}) is None
    data = photos.load_photos(out)
    data["stories"]["1"]["chosen"] = None  # "no photo"
    photos.save_photos(out, data)
    assert photos.chosen(out, story) is None


def test_photo_card_replaces_the_plain_card(cars: Sector) -> None:
    out, c = draft(cars)
    llm = FakeLLM([{"subject": "Doha traffic", "brand": ""}])
    photos.run(cars, out, c, llm=llm, client=client_for([commons_page("Doha traffic")]), only=1)
    brand = load_brand(cars.pack_dir)
    build_images(c, cars.pack_dir, brand, out)
    for lang in ("ar", "en"):
        assert existing_card(out, 1, lang) == card_path(out, 1, lang, photo=True)
        assert not card_path(out, 1, lang).exists()
        assert Image.open(existing_card(out, 1, lang)).size == (1200, 630)
        assert existing_card(out, 2, lang).suffix == ".png"  # no photo: the plain card

    folder = kit.build_kit(cars, out, c)
    assert (folder / "en" / "card_1.jpg").exists() and (folder / "en" / "card_2.png").exists()
    md = (folder / "en" / "kit.md").read_text("utf-8")
    assert "Image: card_1.jpg" in md
    assert "Photo: Jane Doe, CC BY-SA 4.0, via Wikimedia Commons" in md
    assert "https://commons.wikimedia.org/wiki/File:Doha_traffic.jpg" in md
    email = (folder / "email_ar.html").read_text("utf-8")
    assert 'src="ar/card_1.jpg"' in email and "صورة: Jane Doe" in email

    data = photos.load_photos(out)  # "no photo": back to the plain card
    data["stories"]["1"]["chosen"] = None
    photos.save_photos(out, data)
    build_images(c, cars.pack_dir, brand, out)
    assert existing_card(out, 1, "en").suffix == ".png"
    assert not card_path(out, 1, "en", photo=True).exists()
