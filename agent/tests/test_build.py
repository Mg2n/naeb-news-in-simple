"""Phase 3: brand.yaml, cards, memes, logo and the two emails."""

import importlib.util
import json
from dataclasses import replace
from pathlib import Path

import pytest
from PIL import Image

from newsinsimple import build_email, keynumber
from newsinsimple.brand import BrandError, load_brand
from newsinsimple.build_email import (
    BuildError,
    build,
    draft_slugs,
    email_problems,
    latest_slug,
    longdate,
)
from newsinsimple.cards import (
    CARD_MAX_BYTES,
    CARD_SIZE,
    MEME_BOTTOM_BAND,
    MEME_TOP_BAND,
    CardError,
    CardFacts,
    balanced_wrap,
    card_facts,
    font,
    icon_image,
    meme_template,
    png_bytes,
    render_card,
    render_meme,
    shape,
)
from newsinsimple.config import Settings
from newsinsimple.keynumber import KeyNumber
from newsinsimple.sector import SECTORS_DIR, Sector


def story(n: int, lang: str) -> dict:
    head = {"ar": f"وزارة التجارة تستدعي {n},700 مركبة", "en": f"Story {n} headline here"}
    body = {
        "ar": f"أعلنت الوزارة استدعاء {n},700 مركبة من طرازات 2024 بسبب خلل.",
        "en": f"The ministry is recalling {n},700 vehicles from 2024 models over a fault.",
    }
    return {
        "position": n,
        "headline": head[lang],
        "body": body[lang],
        "topic_type": "recall",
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
@pytest.mark.parametrize("with_number", [True, False])
def test_card_size_and_weight(cars: Sector, lang: str, with_number: bool) -> None:
    brand = load_brand(cars.pack_dir)
    kn = KeyNumber("50000", "50,000", *(("", "ر.ق") if lang == "ar" else ("QAR", "")))
    kn = replace(kn, direction="down")  # arrow + currency: the widest number line
    facts = CardFacts(brand.topic("recall").label(lang), "alert", kn if with_number else None)
    img = render_card(facts, "Gulf News", 1, "News In Simple", lang, brand)
    assert img.size == CARD_SIZE
    assert len(png_bytes(img, CARD_MAX_BYTES)) <= CARD_MAX_BYTES


def test_card_facts_use_topic_label_and_body_number(cars: Sector) -> None:
    facts = card_facts(content(), load_brand(cars.pack_dir))
    assert facts[(1, "ar")].label == "استدعاء" and facts[(1, "en")].label == "Recall"
    assert facts[(2, "ar")].number.number == "2,700" == facts[(2, "en")].number.number
    assert facts[(1, "en")].alt == "Recall: 1,700 vehicles"
    assert facts[(1, "ar")].alt == "استدعاء: 1,700 مركبة"


def test_card_facts_refuse_a_number_not_in_the_body(cars: Sector, monkeypatch) -> None:
    fake = KeyNumber("999", "999")
    monkeypatch.setattr(keynumber, "pick", lambda stories: {lang: fake for lang in stories})
    with pytest.raises(CardError, match="999 is not in the body"):
        card_facts(content(), load_brand(cars.pack_dir))


def test_every_cars_topic_has_a_label_and_icon(cars: Sector) -> None:
    brand = load_brand(cars.pack_dir)
    for t in cars.topic_types:
        assert t in brand.topics, t
        assert icon_image(brand.topics[t].icon, 40, (255, 255, 255)).getbbox()  # draws something


def test_bad_topic_icon(tmp_path: Path) -> None:
    (tmp_path / "brand.yaml").write_text(
        "topics:\n  recall: {ar: استدعاء, en: Recall, icon: rocket}\n  other: {ar: خبر}\n",
        encoding="utf-8",
    )
    with pytest.raises(BrandError, match="rocket") as e:
        load_brand(tmp_path)
    assert "topics.other needs: en, icon" in str(e.value)


def test_meme_captions_stay_in_their_bands(cars: Sector) -> None:
    tpl = meme_template(cars.pack_dir, "parking")
    long_top = "كلمات كثيرة جدًا في أعلى الصورة حتى تحتاج سطرين"
    long_bottom = "وكلمات كثيرة أخرى في أسفل الصورة حتى تحتاج سطرين أيضًا"
    img = render_meme(tpl, long_top, long_bottom, "ar")
    plain = Image.open(tpl).convert("RGB")
    y0, y1 = int(800 * MEME_TOP_BAND), int(800 * (1 - MEME_BOTTOM_BAND))
    middle = (0, y0, 1200, y1)
    assert img.crop(middle).tobytes() == plain.crop(middle).tobytes()  # nothing drawn there
    assert img.crop((0, 0, 1200, y0)).tobytes() != plain.crop((0, 0, 1200, y0)).tobytes()


def test_meme_scene_guard_refuses_objects_in_caption_bands() -> None:
    spec = importlib.util.spec_from_file_location(
        "cars_memes_draw", SECTORS_DIR / "cars" / "memes" / "draw.py"
    )
    draw = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(draw)
    cv = draw.Canvas()
    cv.key("car", 300, 600)
    cv.check_keys("ok")
    cv.key("pump", 400, 700)
    with pytest.raises(ValueError, match="pump"):
        cv.check_keys("bad")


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
    (tmp_path / "2026-12-06-rehearsal").mkdir()  # a copy, not an issue
    (tmp_path / "2026-12-06-rehearsal" / "content.json").write_text("{}")
    assert latest_slug(tmp_path) == "2026-12-06"
    assert draft_slugs(tmp_path) == ["2026-11-29", "2026-12-06"]


def test_build_writes_both_emails(cars: Sector, tmp_path: Path) -> None:
    out = tmp_path / "out"
    build(cars, out, content(), "https://news.example")
    ar = (out / "email_ar.html").read_text(encoding="utf-8")
    en = (out / "email_en.html").read_text(encoding="utf-8")
    assert '<html dir="rtl" lang="ar"' in ar and '<html dir="ltr" lang="en"' in en
    # Sector paths on the site: images, web version and puzzle.
    assert "https://news.example/issues/cars/2026-12-06/cards/1_ar.png" in ar
    assert "https://news.example/issues/cars/2026-12-06/meme_en.png" in en
    assert "https://news.example/issues/cars/2026-12-06/logo_ar.png" in ar
    assert "https://news.example/ar/cars/mishwar/2026-12-06" in ar
    assert "https://news.example/en/cars/mishwar/2026-12-06" in en
    assert "https://news.example/ar/cars/issues/2026-12-06" in ar
    assert "https://news.example/en/cars/issues/2026-12-06" in en
    assert "/ar/mishwar/" not in ar and "news.example/issues/2026" not in en
    assert "{{unsubscribe_url}}" in ar and "{{unsubscribe_url}}" in en
    assert "المصدر" in ar and "Source" in en
    assert "?a=1&amp;b=2" in en  # source URL escaped
    assert 'src="./cards/2_en.png"' in (out / "preview_en.html").read_text(encoding="utf-8")
    for lang in ("ar", "en"):
        assert email_problems((out / f"email_{lang}.html").read_text("utf-8"), lang) == []
        assert (out / "cards" / f"3_{lang}.png").stat().st_size <= CARD_MAX_BYTES
        assert (out / f"meme_{lang}.png").exists() and (out / f"logo_{lang}.png").exists()


def test_emails_load_the_site_font_before_the_fallback_stack(cars: Sector, tmp_path: Path) -> None:
    build(cars, tmp_path, content(), "https://news.example")
    for lang in ("ar", "en"):
        html = (tmp_path / f"email_{lang}.html").read_text("utf-8")
        for weight, name in ((400, "Regular"), (600, "SemiBold"), (700, "Bold")):
            url = f"https://news.example/fonts/IBMPlexSansArabic-{name}.woff2"
            assert f"src:url('{url}') format('woff2')" in html and f"font-weight:{weight}" in html
        assert html.index("@font-face") < html.index("Tahoma, Arial")
        assert "font-display:swap" in html
        assert "fonts.googleapis" not in html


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
