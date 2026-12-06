"""Phase 3: brand.yaml, cards, memes, logo and the two emails."""

import json
from pathlib import Path

import pytest
from PIL import Image

from newsinsimple import build_email
from newsinsimple.brand import BrandError, load_brand
from newsinsimple.build_email import (
    BuildError,
    build,
    email_problems,
    latest_slug,
    longdate,
)
from newsinsimple.cards import (
    CARD_MAX_BYTES,
    CARD_SIZE,
    CardError,
    balanced_wrap,
    font,
    meme_template,
    png_bytes,
    render_card,
    shape,
)
from newsinsimple.config import Settings
from newsinsimple.sector import Sector


def story(n: int, lang: str) -> dict:
    head = {"ar": f"وزارة التجارة تستدعي {n}700 مركبة بسبب خلل", "en": f"Story {n} headline here"}
    return {
        "position": n,
        "headline": head[lang],
        "body": "نص الخبر." if lang == "ar" else "Body text.",
        "source_name": "جلف نيوز" if lang == "ar" else "Gulf News",
        "source_url": f"https://example.com/{n}?a=1&b=2",
    }


def content(template: str = "traffic") -> dict:
    def edition(lang: str) -> dict:
        return {
            "newsletter_name": "الأخبار ببساطة" if lang == "ar" else "News In Simple",
            "dir": "rtl" if lang == "ar" else "ltr",
            "intro": "مقدمة" if lang == "ar" else "Intro",
            "meme": {"template": template, "top_text": "أعلى", "bottom_text": "أسفل"},
            "stories": [story(n, lang) for n in (1, 2, 3)],
        }

    return {"slug": "2026-12-06", "issue_number": 1, "ar": edition("ar"), "en": edition("en")}


# ---------- brand ----------


def test_cars_brand_loads(cars: Sector) -> None:
    brand = load_brand(cars.pack_dir)
    assert brand.primary == "#0F5C4C" and brand.accent == "#E8772E"
    assert brand.puzzle_text("name", "en") == "Mishwar"


def test_blank_brand_uses_defaults(tmp_path: Path) -> None:
    (tmp_path / "brand.yaml").write_text("# only comments\n", encoding="utf-8")
    assert load_brand(tmp_path).pattern == "road_lines"


def test_bad_brand_lists_every_problem(tmp_path: Path) -> None:
    (tmp_path / "brand.yaml").write_text(
        'colors: {primary: "green", pink: "#FF00FF"}\npattern: zigzag\nlogo: x\n', encoding="utf-8"
    )
    with pytest.raises(BrandError) as e:
        load_brand(tmp_path)
    msg = str(e.value)
    assert "4 problems" in msg and "primary" in msg and "zigzag" in msg and "logo" in msg


# ---------- text and cards ----------


def test_arabic_is_shaped_and_reversed() -> None:
    out = shape("سعر 95", "ar")
    assert out != "سعر 95" and "95" in out  # joined letter forms, digits kept in order
    assert shape("Price 95", "en") == "Price 95"


def test_balanced_wrap_has_no_lone_last_word() -> None:
    f = font("bold", 76)
    lines = balanced_wrap("Finally, some good news for drivers", f, 1128, "en")
    assert len(lines) == 2 and len(lines[1].split()) > 1


@pytest.mark.parametrize("lang", ["ar", "en"])
def test_card_size_and_weight(cars: Sector, lang: str) -> None:
    brand = load_brand(cars.pack_dir)
    s = story(1, lang)
    img = render_card(s["headline"], s["source_name"], 1, "News In Simple", lang, brand)
    assert img.size == CARD_SIZE
    assert len(png_bytes(img, CARD_MAX_BYTES)) <= CARD_MAX_BYTES


def test_png_too_big_fails() -> None:
    noise = Image.effect_noise((600, 600), 120).convert("RGB")
    with pytest.raises(CardError):
        png_bytes(noise, 1000)


def test_every_cars_meme_template_exists(cars: Sector) -> None:
    for t in cars.meme_templates:
        assert Image.open(meme_template(cars.pack_dir, t)).size == (1200, 800)


def test_unknown_meme_template_names_the_ones_we_have(cars: Sector) -> None:
    with pytest.raises(CardError, match="Available: .*traffic"):
        meme_template(cars.pack_dir, "space_rocket")


# ---------- emails ----------


def test_longdate() -> None:
    assert longdate("2026-12-06", "ar") == "6 ديسمبر 2026"
    assert longdate("2026-01-25", "en") == "25 January 2026"


def test_latest_slug(tmp_path: Path) -> None:
    for slug in ("2026-11-29", "2026-12-06"):
        (tmp_path / slug).mkdir()
        (tmp_path / slug / "content.json").write_text("{}")
    (tmp_path / "2026-12-13").mkdir()  # no content.json: not a draft
    assert latest_slug(tmp_path) == "2026-12-06"


def test_build_writes_both_emails(cars: Sector, tmp_path: Path) -> None:
    out = tmp_path / "out"
    build(cars, out, content(), "https://news.example")
    ar = (out / "email_ar.html").read_text(encoding="utf-8")
    en = (out / "email_en.html").read_text(encoding="utf-8")
    assert '<html dir="rtl" lang="ar"' in ar and '<html dir="ltr" lang="en"' in en
    assert "https://news.example/issues/2026-12-06/cards/1_ar.png" in ar
    assert "https://news.example/issues/2026-12-06/meme_en.png" in en
    assert "https://news.example/ar/mishwar/2026-12-06" in ar
    assert "https://news.example/en/issues/2026-12-06" in en
    assert "{{unsubscribe_url}}" in ar and "{{unsubscribe_url}}" in en
    assert "المصدر" in ar and "Source" in en
    assert "?a=1&amp;b=2" in en  # source URL escaped
    assert 'src="./cards/2_en.png"' in (out / "preview_en.html").read_text(encoding="utf-8")
    for lang in ("ar", "en"):
        assert email_problems((out / f"email_{lang}.html").read_text("utf-8"), lang) == []
        assert (out / "cards" / f"3_{lang}.png").stat().st_size <= CARD_MAX_BYTES
        assert (out / f"meme_{lang}.png").exists() and (out / f"logo_{lang}.png").exists()


def test_build_rejects_html_tricks_in_text(cars: Sector, tmp_path: Path) -> None:
    c = content()
    c["en"]["stories"][0]["headline"] = '<img src="x">'
    build(cars, tmp_path, c, "https://news.example")
    assert '<img src="x">' not in (tmp_path / "email_en.html").read_text("utf-8")


def test_email_problems_catch_missing_alt_size_and_unsubscribe() -> None:
    html = '<html dir="ltr" lang="en"><img src="a.png"><img src="b.png" alt=" ">' + "x" * 103_000
    problems = email_problems(html, "en")
    assert any("KB" in p for p in problems)
    assert sum("without alt" in p for p in problems) == 2
    assert any("unsubscribe_url" in p for p in problems)


def test_build_fails_on_a_check(cars: Sector, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(build_email, "MAX_EMAIL_BYTES", 100)
    with pytest.raises(BuildError, match="max 100 KB"):
        build(cars, tmp_path, content(), "https://news.example")


def test_main_builds_latest_draft(cars: Sector, monkeypatch, capsys) -> None:
    out = cars.output_dir / "2026-12-06"
    out.mkdir(parents=True)
    (out / "content.json").write_text(json.dumps(content()), encoding="utf-8")
    monkeypatch.setattr(build_email, "load_active", lambda _id: cars)
    monkeypatch.setattr(build_email, "load_settings", lambda: Settings(site_url=""))
    assert build_email.main([]) == 0
    assert "SITE_URL is empty" in capsys.readouterr().out
    assert "SITE_URL.invalid" in (out / "email_ar.html").read_text("utf-8")
