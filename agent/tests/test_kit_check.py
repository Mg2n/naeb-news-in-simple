"""make kit-check: the code-checked items of docs/generation-checklist.md on an exported kit."""

from datetime import date
from pathlib import Path

import pytest

from newsinsimple import backup, kit, kit_check, review
from newsinsimple.sector import Sector
from tests.test_review_app import WEEK, draft, wrong_number  # noqa: F401 (fixture)


def results(items: list[kit_check.Item]) -> dict[str, str]:
    return {it.name: it.result for it in items}


@pytest.fixture
def exported(cars: Sector, draft: Path) -> Path:  # noqa: F811
    review.export_kit(cars, draft, review.load_content(draft))
    return kit.kit_dir(cars, WEEK)


def test_a_good_kit_passes_once_backed_up(cars: Sector, exported: Path, tmp_path: Path) -> None:
    root = tmp_path / "backups"
    items = kit_check.check_kit(cars, WEEK, status_of=None, backups_root=root)
    r = results(items)
    assert r.pop("a backup made") == "FAIL"
    assert r.pop("one source link per story, answering") == "WARN"  # offline
    assert set(r.values()) == {"PASS"}, [i.line() for i in items if i.result != "PASS"]
    backup.make_backup(cars, date.today(), root)
    r = results(kit_check.check_kit(cars, WEEK, status_of=None, backups_root=root))
    assert r["a backup made"] == "PASS"


def test_missing_files_and_an_outdated_kit_fail(cars: Sector, draft: Path, exported: Path) -> None:  # noqa: F811
    (exported / "en" / "meme.png").unlink()
    content = review.load_content(draft)
    content["status"], content["kit_outdated"] = review.DRAFT, True
    review.save_content(draft, content)
    items = {it.name: it for it in kit_check.check_kit(cars, WEEK, status_of=None)}
    assert items["every kit file there"].result == "FAIL"
    assert "en/meme.png" in items["every kit file there"].detail
    assert items["kit is up to date"].result == "FAIL"
    assert items["meme picked"].result == "FAIL"


def test_the_checks_run_again_and_respect_reviewed_ok(
    cars: Sector,
    draft: Path,  # noqa: F811
    exported: Path,  # noqa: F811
) -> None:
    content = review.load_content(draft)
    good, bad = content["en"]["stories"][1]["body"], wrong_number(draft, 2, "12", "99")
    content["en"]["stories"][1]["body"] = bad
    review.save_content(draft, content)  # changed behind the app's back: content.json is stale
    items = {it.name: it for it in kit_check.check_kit(cars, WEEK, status_of=None)}
    assert items["every number is in the source article"].result == "FAIL"
    # Marked reviewed, OK in the app: it passes, with the note.
    content["en"]["stories"][1]["body"] = good
    review.save_content(draft, content)
    review.save_texts(cars, draft, review.load_content(draft), {"s2_en_body": bad})
    [f] = review.open_failures(review.load_content(draft))
    review.mark_reviewed(draft, review.load_content(draft), f["key"], "the article says 99")
    items = {it.name: it for it in kit_check.check_kit(cars, WEEK, status_of=None)}
    item = items["every number is in the source article"]
    assert item.result == "PASS" and "the article says 99" in item.detail
    assert items["model checks done"].result == "FAIL"  # queued by the save, not run yet


def test_a_dead_link_and_a_missing_credit_fail(cars: Sector, draft: Path, exported: Path) -> None:  # noqa: F811
    from newsinsimple.checks import LinkStatus

    md = exported / "ar" / "kit.md"
    content = review.load_content(draft)
    md.write_text(md.read_text("utf-8").replace("صورة: Jane Doe", "صورة"), "utf-8")
    items = {it.name: it for it in kit_check.check_kit(
        cars, WEEK, status_of=lambda url: LinkStatus(404, url))}  # fmt: skip
    assert items["one source link per story, answering"].result == "FAIL"
    photo = items["each story's photo chosen or no photo, with its credit"]
    assert photo.result == "FAIL" and "story 1 ar" in photo.detail
    assert content["status"] == review.EXPORTED


def test_subject_section_parsing() -> None:
    md = "## Subject line\n\n```text\nIssue 3: hello\n```\n\n## Preview text\n\nnone\n"
    assert kit_check._section(md, "Subject line") == "Issue 3: hello"
    assert kit_check._section(md, "Preview text") == ""
