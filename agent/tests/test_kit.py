"""The copy kit (make kit) and the Mishwar puzzle images."""

import json
import re
import zipfile
from pathlib import Path

import pytest
from PIL import Image

from newsinsimple import kit, mishwar
from newsinsimple.brand import load_brand
from newsinsimple.build_email import environment
from newsinsimple.sector import Sector
from tests.test_build import content


def draft(sector: Sector, slug: str, number: int) -> tuple[Path, dict]:
    c = {**content(), "slug": slug, "issue_number": number}
    out = sector.output_dir / slug
    out.mkdir(parents=True)
    (out / "content.json").write_text(json.dumps(c), encoding="utf-8")
    return out, c


# ---------- puzzle ----------


def test_puzzle_matches_the_site_generator() -> None:
    """Same seed, same grid as site/src/lib/mishwar.ts (its value for cars 2026-12-06)."""
    p = mishwar.generate("cars", "2026-12-06")
    assert (p.start, p.end, p.checkpoints) == (33, 17, [12, 13, 20, 5, 9, 29])


@pytest.mark.parametrize("slug", [f"2026-{m:02d}-{d:02d}" for m in (1, 6, 12) for d in (4, 11, 18)])
def test_every_puzzle_is_solvable(slug: str) -> None:
    p = mishwar.generate("cars", slug)
    assert mishwar.is_solution(p, p.solution)
    assert len(p.checkpoints) == mishwar.CHECKPOINTS
    assert p.start not in p.checkpoints and p.end not in p.checkpoints


def test_is_solution_refuses_bad_routes() -> None:
    p = mishwar.generate("cars", "2026-12-06")
    assert not mishwar.is_solution(p, p.solution[:-1])
    assert not mishwar.is_solution(p, list(reversed(p.solution)))
    jumped = [p.solution[0], *p.solution[2:], p.solution[1]]
    assert not mishwar.is_solution(p, jumped)


def test_puzzle_images(cars: Sector, tmp_path: Path) -> None:
    brand = load_brand(cars.pack_dir)
    p = mishwar.generate("cars", "2026-12-06")
    play, solved = mishwar.save_images(p, "مشوار", 1, "ar", brand, cars.pack_dir, tmp_path)
    for path in (play, solved):
        assert Image.open(path).size == (mishwar.IMAGE_W, mishwar.IMAGE_H)
        assert path.stat().st_size <= mishwar.MAX_BYTES
    # The route is drawn on the solution only: its dark asphalt shows between two route squares.
    x0, y0 = mishwar._centre(p.solution[0], p.size)
    x1, y1 = mishwar._centre(p.solution[1], p.size)
    off = mishwar.GRID / p.size * 0.12  # beside the dashed centre line
    mid = (
        int((x0 + x1) / 2 + (off if x0 == x1 else 0)),
        int((y0 + y1) / 2 + (off if y0 == y1 else 0)),
    )
    assert Image.open(solved).convert("RGB").getpixel(mid) == (59, 58, 56)
    assert Image.open(play).convert("RGB").getpixel(mid) != (59, 58, 56)


# ---------- kit ----------


def test_kit_has_everything_to_paste(cars: Sector) -> None:
    out, c = draft(cars, "2026-12-06", 1)
    folder = kit.build_kit(cars, out, c)
    assert folder == cars.data_dir / "kits" / "2026-12-06"
    for lang in ("ar", "en"):
        files = {p.name for p in (folder / lang).iterdir()}
        assert files == {"card_1.png", "card_2.png", "card_3.png", "meme.png", "logo.png",
                         "mishwar.png", "kit.md"}  # fmt: skip
        with zipfile.ZipFile(folder / f"{lang}.zip") as z:
            assert {Path(n).name for n in z.namelist() if not n.endswith("/")} == files
        assert (folder / "next_week" / f"mishwar_solution_{lang}.png").exists()

        email = (folder / f"email_{lang}.html").read_text("utf-8")
        for name in ("card_1.png", "card_3.png", "meme.png", "logo.png", "mishwar.png"):
            assert f'src="{lang}/{name}"' in email
        assert "http" not in email.split("<body")[1].replace("https://example.com/", "")
        assert "@font-face" not in email
        assert "{{ unsubscribe }}" in email

    md = (folder / "en" / "kit.md").read_text("utf-8")
    order = ["## Subject line", "## Preview text", "## Intro", "## Story 1", "## Story 2",
             "## Story 3", "## Meme", "## Mishwar", "## Footer line"]  # fmt: skip
    positions = [md.index(h) for h in order]
    assert positions == sorted(positions)
    assert "Issue 1: Story 1 headline here" in md  # subject
    assert "Story 2 headline here · Story 3 headline here" in md  # preview text
    assert "Source: Gulf News" in md and "https://example.com/1?a=1&b=2" in md  # not escaped
    assert "You get this email because you subscribed to News In Simple." in md
    assert "Last week" not in md  # first issue: no solution yet
    ar = (folder / "ar" / "kit.md").read_text("utf-8")
    assert "المصدر: جلف نيوز" in ar and "مشوار #1" in ar


def test_kit_adds_last_weeks_solution(cars: Sector) -> None:
    draft(cars, "2026-12-06", 1)
    out, c = draft(cars, "2026-12-13", 2)
    folder = kit.build_kit(cars, out, c)
    assert (folder / "ar" / "last_week_solution.png").exists()
    md = (folder / "en" / "kit.md").read_text("utf-8")
    assert "## Last week's solution" in md and "Mishwar solved (issue 1)" in md
    assert 'src="en/last_week_solution.png"' in (folder / "email_en.html").read_text("utf-8")


def test_kit_is_rebuilt_from_scratch(cars: Sector) -> None:
    out, c = draft(cars, "2026-12-06", 1)
    stale = kit.kit_dir(cars, "2026-12-06") / "ar" / "old.png"
    stale.parent.mkdir(parents=True)
    stale.write_bytes(b"x")
    kit.build_kit(cars, out, c)
    assert not stale.exists()


def test_main(cars: Sector, monkeypatch, capsys, ready_opened: list[Path]) -> None:
    draft(cars, "2026-12-06", 1)
    monkeypatch.setattr(kit, "load_issue", lambda s, slug: (cars, *_load(cars, slug)))
    assert kit.main(["--slug", "2026-12-06"]) == 0
    out = capsys.readouterr().out
    assert "Kit ready" in out and "Ready to send:" in out
    assert ready_opened == [kit.ready_dir(cars, "2026-12-06")]


# ---------- ready/<slug>/: the issue as it reads ----------


def test_ready_folder_reads_like_the_email(cars: Sector) -> None:
    draft(cars, "2026-11-29", 1)
    out, c = draft(cars, "2026-12-06", 2)
    kit.build_kit(cars, out, c)
    ready = kit.ready_dir(cars, "2026-12-06")
    assert ready == cars.data_dir.parent.parent / "ready" / "2026-12-06"
    files = {p.name for p in ready.iterdir()}
    for lang in ("ar", "en"):
        assert {f"card_{n}_{lang}.png" for n in (1, 2, 3)} <= files
        assert {
            f"{x}_{lang}.png" for x in ("meme", "logo", "mishwar", "last_week_solution")
        } <= files
        md = (ready / f"issue_{lang}.md").read_text("utf-8")
        images = re.findall(r"!\[[^\]]*\]\(([^)]+)\)", md)
        assert images and all(name in files for name in images)  # every image shows inline
        assert images == [f"logo_{lang}.png", *(f"card_{n}_{lang}.png" for n in (1, 2, 3)),
                          f"meme_{lang}.png", f"mishwar_{lang}.png",
                          f"last_week_solution_{lang}.png"]  # fmt: skip
        assert "{{ unsubscribe }}" in md
    en = (ready / "issue_en.md").read_text("utf-8")
    assert not en.startswith("<div")
    assert "```text\nIssue 2: Story 1 headline here\n```" in en  # subject, ready to copy
    assert "```text\nStory 2 headline here · Story 3 headline here\n```" in en  # preview
    order = ["**Subject**", "**Preview text**", "Intro", "**1. Story 1 headline here**",
             "Source: [Gulf News](https://example.com/1?a=1&b=2)", "**2. ", "**3. ",
             "## Meme of the week", "## Mishwar", "Mishwar solved (issue 1)",
             "You get this email because you subscribed to News In Simple."]  # fmt: skip
    found = [en.index(x) for x in order]
    assert found == sorted(found), order
    ar = (ready / "issue_ar.md").read_text("utf-8")
    assert ar.startswith('<div dir="rtl">\n\n') and ar.rstrip().endswith("</div>")
    assert "المصدر: [جلف نيوز](https://example.com/1?a=1&b=2)" in ar


def test_a_photo_credit_follows_its_story(cars: Sector) -> None:
    out, c = draft(cars, "2026-12-06", 1)
    md = kit.issue_markdown(
        environment(),
        {**kit.kit_context(c, "en", load_brand(cars.pack_dir), cars, out, None)},
        {**{f"card_{n}.png": f"card_{n}_en.png" for n in (1, 2, 3)}, "meme.png": "m.png",
         "logo.png": "l.png", "mishwar.png": "p.png"},
    )  # fmt: skip
    assert "<small>" not in md  # no photo chosen: no credit line


def _load(sector: Sector, slug: str) -> tuple[Path, dict]:
    out = sector.output_dir / slug
    return out, json.loads((out / "content.json").read_text("utf-8"))
