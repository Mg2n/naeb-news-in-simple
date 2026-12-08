"""The review app (FastAPI TestClient, the model mocked): edits, checks, reviewed-OK, meme and
photo pickers, export, sent, regenerate, find photos, and the schedule scripts."""

import html
import io
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from newsinsimple import kit, photos, review, review_app
from newsinsimple.cards import card_path, existing_card
from newsinsimple.checks import LinkStatus
from newsinsimple.db import connect
from newsinsimple.rank import Timer
from newsinsimple.sector import Sector
from newsinsimple.write import write_issue
from tests.test_write import RoutingLLM, seed

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import install_schedule  # noqa: E402
import run_draft  # noqa: E402

WEEK = "2026-11-29"
LONG = "This headline is now far too long for the rule of eight words"  # a warning only


def body(draft: Path, n: int) -> str:
    return review.load_content(draft)["en"]["stories"][n - 1]["body"]


def wrong_number(draft: Path, n: int, old: str, new: str) -> str:
    """Story n's English body with a number the article does not have (a check failure)."""
    text = body(draft, n)
    assert old in text
    return text.replace(old, new)


class LLM(RoutingLLM):
    """RoutingLLM plus the photo prompts; counts the model calls."""

    def __init__(self) -> None:
        self.calls = 0

    def generate_json(self, prompt: str, schema: dict[str, Any]) -> str:
        self.calls += 1
        if '"company"' in json.dumps(schema):
            return json.dumps({"subject": "Doha traffic", "brand": "", "company": "",
                               "country": "Qatar"})  # fmt: skip
        if "answer" in schema.get("properties", {}):
            return '{"answer": "yes"}'
        return super().generate_json(prompt, schema)


def jpeg(w: int = 1600, h: int = 900, color: tuple[int, int, int] = (90, 120, 150)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, "JPEG")
    return buf.getvalue()


@pytest.fixture
def draft(cars: Sector, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A real draft written by write_issue with a mocked model, plus 2 photos and a logo."""
    monkeypatch.setenv("TIMEZONE", "Asia/Riyadh")
    with connect(cars.db_path) as conn:
        seed(conn, WEEK)
    ok = lambda url: LinkStatus(200, url)  # noqa: E731
    assert write_issue(cars, WEEK, Timer(), llm=RoutingLLM(), status_of=ok) == 0
    out = cars.output_dir / WEEK
    content = review.load_content(out)
    folder = photos.photos_path(out).parent
    folder.mkdir(parents=True)
    (folder / "1_1.jpg").write_bytes(jpeg())
    (folder / "1_2.jpg").write_bytes(jpeg(color=(200, 80, 40)))
    logo = Image.new("RGBA", (1000, 200), (0, 0, 0, 0))
    logo.paste((20, 60, 140, 255), (100, 50, 900, 150))
    logo.save(folder / "1_logo.png")

    def cand(file: str, kind: str = "photo", older: bool = False) -> dict[str, Any]:
        word = "Logo" if kind == "logo" else "Photo"
        return {"file": file, "origin": "commons", "source_url": f"https://commons.example/{file}",
                "image_url": "", "author": "Jane Doe", "licence": "CC BY-SA 4.0",
                "licence_url": "", "credit_ar": "صورة: Jane Doe", "width": 1600, "height": 900,
                "credit_en": f"{word}: Jane Doe, CC BY-SA 4.0, via Wikimedia Commons",
                "kind": kind, "title": file, "older_generation": older}  # fmt: skip

    url = content["en"]["stories"][0]["source_url"]
    photos.save_photos(out, {"stories": {"1": {
        "subject": "Fuel station", "brand": "", "company": "Aramco", "country": "SA",
        "model_years": [], "story_url": url, "chosen": 0,
        "candidates": [cand("1_1.jpg"), cand("1_2.jpg", older=True), cand("1_logo.png", "logo")],
    }}})  # fmt: skip
    review.rebuild_images(cars, out, content)
    return out


@pytest.fixture
def app(cars: Sector, draft: Path) -> tuple[TestClient, LLM, list[Path]]:
    llm, opened = LLM(), []
    client = httpx.Client(transport=httpx.MockTransport(lambda r: _fake_web(r)))
    api = review_app.create_app(
        cars,
        llm=lambda: llm,
        status_of=lambda url: LinkStatus(200, url),
        sync_jobs=True,
        photo_client=client,
        finder=opened.append,
    )
    return TestClient(api), llm, opened


def _fake_web(request: httpx.Request) -> httpx.Response:
    if str(request.url).startswith(photos.COMMONS_API):
        page = {"title": "File:Doha_traffic_jam.jpg", "index": 1, "imageinfo": [{
            "width": 4000, "height": 2600, "mime": "image/jpeg",
            "thumburl": "https://upload.example/d.jpg",
            "descriptionurl": "https://commons.wikimedia.org/wiki/File:Doha_traffic_jam.jpg",
            "extmetadata": {"License": {"value": "cc0"}, "LicenseShortName": {"value": "CC0"},
                            "Artist": {"value": "Ann"}}}]}  # fmt: skip
        return httpx.Response(200, json={"query": {"pages": [page]}})
    return httpx.Response(200, content=jpeg())


def post(client: TestClient, url: str, data: dict[str, str]) -> httpx.Response:
    r = client.post(url, data=data, follow_redirects=False)
    assert r.status_code == 303, r.text
    return r


def content(draft: Path) -> dict[str, Any]:
    return review.load_content(draft)


def failure_keys(draft: Path) -> list[str]:
    return [f["key"] for f in review.failures(content(draft))]


# ---------- pages ----------


def test_list_and_issue_pages(app: tuple, draft: Path) -> None:
    client, _, _ = app
    home = client.get("/")
    assert home.status_code == 200 and f"/issues/{WEEK}" in home.text and "Draft" in home.text
    page = client.get(f"/issues/{WEEK}")
    assert page.status_code == 200
    for text in (
        "Export copy kit",
        "Regenerate story 2",
        "Logo card",
        "Older generation",
        "No photo",
        "Find photos again",
        "Pick this",
        'dir="rtl"',
        "htmx.min.js",
    ):
        assert text in page.text, text
    assert "Send" not in page.text.replace("Sent from Brevo", "").replace("Send date", "")
    assert client.get("/issues/2026-01-04").status_code == 404


def test_email_previews_use_the_kit_layout(app: tuple) -> None:
    client, _, _ = app
    html = client.get(f"/issues/{WEEK}/email/ar").text
    assert f'<base href="/issues/{WEEK}/kitview/">' in html and 'dir="rtl"' in html
    assert 'src="ar/card_1.jpg"' in html and 'src="ar/mishwar.png"' in html
    assert "{{ unsubscribe }}" in html  # Brevo's tag, as in the kit
    for name in ("card_1.jpg", "card_2.png", "meme.png", "logo.png", "mishwar.png"):
        r = client.get(f"/issues/{WEEK}/kitview/ar/{name}")
        assert r.status_code == 200 and r.headers["content-type"].startswith("image/"), name
    assert client.get(f"/issues/{WEEK}/kitview/ar/../../content.json").status_code == 404
    assert client.get(f"/issues/{WEEK}/photo/..%2Fcontent.json").status_code == 404


def test_the_app_listens_on_localhost_only() -> None:
    assert review_app.HOST == "127.0.0.1"


# ---------- edits and checks ----------


def test_edit_reruns_checks_and_rebuilds_cards(app: tuple, draft: Path) -> None:
    client, llm, _ = app
    assert content(draft)["checks"]["failures"] == []
    good = body(draft, 2)
    before = card_path(draft, 2, "en").stat().st_mtime_ns
    llm.calls = 0
    post(client, f"/issues/{WEEK}/texts",
         {"s2_en_headline": LONG, "s2_en_body": wrong_number(draft, 2, "12", "99")})  # fmt: skip
    c = content(draft)
    assert c["en"]["stories"][1]["headline"] == LONG
    fails = c["checks"]["failures"]
    assert [(f["check"], f["story"], f["lang"]) for f in fails] == [("numbers", 2, "en")]
    warns = [(w["check"], w["story"]) for w in c["checks"]["warnings"]]
    assert ("length", 2) in warns  # a long headline is a warning
    assert llm.calls == 6  # factcheck AR + EN and the comparison, for story 2 and the intro
    assert card_path(draft, 2, "en").stat().st_mtime_ns > before
    report = (draft / "report.md").read_text("utf-8")
    assert "## Checks: FAILED (1 failures)" in report
    assert f"edited story 2 headline (en): 'Headline here' -> {LONG!r}" in report
    with connect(_db(draft)) as conn:
        row = conn.execute("SELECT headline_en FROM stories WHERE position = 2").fetchone()
        assert row[0] == LONG

    # Fixing the text clears the failure.
    post(client, f"/issues/{WEEK}/texts", {"s2_en_body": good})
    assert content(draft)["checks"]["failures"] == []


def _db(draft: Path) -> Path:
    return draft.parents[1] / "pipeline.db"


def test_numbers_are_formatted_and_empty_text_is_refused(app: tuple, draft: Path) -> None:
    client, _, _ = app
    post(client, f"/issues/{WEEK}/texts", {"intro_en": "  Fines up to 50000 riyals  this week "})
    assert content(draft)["en"]["intro"] == "Fines up to 50,000 riyals this week"
    r = post(client, f"/issues/{WEEK}/texts", {"s1_ar_headline": "  "})
    assert "error=" in r.headers["location"] and "cannot%20be%20empty" in r.headers["location"]


def test_reviewed_ok_is_saved_logged_and_unblocks_export(app: tuple, draft: Path) -> None:
    client, _, _ = app
    post(client, f"/issues/{WEEK}/texts", {"s2_en_body": wrong_number(draft, 2, "12", "99")})
    r = post(client, f"/issues/{WEEK}/export", {})
    assert "1%20failure%20is%20still%20open" in r.headers["location"]
    assert not kit.kit_dir(_sector(draft), WEEK).exists()
    page = client.get(f"/issues/{WEEK}").text
    assert "Blocked: 1 open failure" in page

    [key] = failure_keys(draft)
    r = post(client, f"/issues/{WEEK}/reviewed", {"key": key, "note": ""})
    assert "error=" in r.headers["location"]  # a note is required
    post(client, f"/issues/{WEEK}/reviewed", {"key": key, "note": "Long on purpose"})
    c = content(draft)
    assert c["reviewed"][0]["note"] == "Long on purpose" and review.open_failures(c) == []
    assert "reviewed, OK: [numbers] story 2" in (draft / "report.md").read_text("utf-8")

    r = post(client, f"/issues/{WEEK}/export", {})
    assert "msg=Copy%20kit%20exported" in r.headers["location"]
    folder = kit.kit_dir(_sector(draft), WEEK)
    assert (folder / "email_ar.html").exists() and (folder / "en.zip").exists()
    assert content(draft)["status"] == review.EXPORTED
    page = client.get(f"/issues/{WEEK}").text
    for link in (
        "kit/email_ar.html",
        "kit/email_en.html",
        "kit/ar/kit.md",
        "kit/en/kit.md",
        "kit/ar.zip",
        "kit/en.zip",
        "Show in Finder",
        "Mark as sent in Brevo",
    ):
        assert link in page, link
    md = client.get(f"/issues/{WEEK}/kit/en/kit.md")
    assert md.status_code == 200 and md.headers["content-type"].startswith("text/plain")


def _sector(draft: Path) -> Sector:
    from newsinsimple.sector import SECTORS_DIR, load_sector

    return load_sector("cars", SECTORS_DIR, draft.parents[2])


def test_a_changed_failure_is_open_again(app: tuple, draft: Path) -> None:
    client, _, _ = app
    post(client, f"/issues/{WEEK}/texts", {"s2_en_body": wrong_number(draft, 2, "12", "99")})
    [key] = failure_keys(draft)
    post(client, f"/issues/{WEEK}/reviewed", {"key": key, "note": "ok"})
    post(client, f"/issues/{WEEK}/texts", {"s2_en_body": wrong_number(draft, 2, "99", "98")})
    assert len(review.open_failures(content(draft))) == 1


# ---------- meme ----------


def test_meme_pick_and_own_captions(app: tuple, draft: Path) -> None:
    client, _, _ = app
    meme = draft / "meme_en.png"
    before = meme.read_bytes()
    post(client, f"/issues/{WEEK}/meme", {"option": "2"})
    c = content(draft)
    assert [o["picked"] for o in c["meme_options"]] == [False, False, True]
    assert c["en"]["meme"]["template"] == c["ar"]["meme"]["template"] == "showroom"
    assert meme.read_bytes() != before
    post(
        client,
        f"/issues/{WEEK}/meme",
        {
            "option": "",
            "template": "parking",
            "top_ar": "أعلى",
            "bottom_ar": "أسفل",
            "top_en": "Top line",
            "bottom_en": "Bottom",
        },
    )
    c = content(draft)
    assert c["en"]["meme"] == {
        "template": "parking",
        "top_text": "Top line",
        "bottom_text": "Bottom",
    }
    assert c["meme_custom"] and not any(o["picked"] for o in c["meme_options"])
    r = post(client, f"/issues/{WEEK}/meme", {"option": "", "template": "nope", "top_en": "x"})
    assert "error=" in r.headers["location"]


# ---------- photos ----------


def test_photo_logo_and_no_photo_switch_the_card(app: tuple, draft: Path) -> None:
    client, _, _ = app
    client.get(f"/issues/{WEEK}")  # builds the images
    assert existing_card(draft, 1, "en").suffix == ".jpg"  # candidate 0 is chosen
    first = existing_card(draft, 1, "en").read_bytes()

    post(client, f"/issues/{WEEK}/photos/1/pick", {"choice": "1"})
    assert photos.load_photos(draft)["stories"]["1"]["chosen"] == 1
    assert existing_card(draft, 1, "ar").suffix == ".jpg"
    assert existing_card(draft, 1, "en").read_bytes() != first

    post(client, f"/issues/{WEEK}/photos/1/pick", {"choice": "2"})  # the logo
    for lang in ("ar", "en"):
        assert existing_card(draft, 1, lang) == card_path(draft, 1, lang)  # .png
        assert not card_path(draft, 1, lang, photo=True).exists()

    post(client, f"/issues/{WEEK}/photos/1/pick", {"choice": "none"})
    assert photos.load_photos(draft)["stories"]["1"]["chosen"] is None
    assert existing_card(draft, 1, "en").suffix == ".png"
    log = (draft / "report.md").read_text("utf-8")
    assert "story 1: chose logo 1_logo.png" in log and "story 1: chose no photo" in log
    r = post(client, f"/issues/{WEEK}/photos/1/pick", {"choice": "7"})
    assert "error=" in r.headers["location"]


def test_stale_photos_are_flagged(app: tuple, draft: Path) -> None:
    client, _, _ = app
    data = photos.load_photos(draft)
    data["stories"]["1"]["story_url"] = "https://old.example/x"
    photos.save_photos(draft, data)
    assert "The story's link changed" in client.get(f"/issues/{WEEK}").text


def test_find_photos_again_with_a_subject(app: tuple, draft: Path) -> None:
    client, _, _ = app
    post(client, f"/issues/{WEEK}/photos/2/find", {"subject": "Doha traffic"})
    entry = photos.load_photos(draft)["stories"]["2"]
    assert entry["subject"] == "Doha traffic" and entry["chosen"] == 0
    assert entry["candidates"][0]["credit_en"] == "Photo: Ann, public domain, via Wikimedia Commons"
    assert existing_card(draft, 2, "en").suffix == ".jpg"
    r = client.get(f"/issues/{WEEK}/job")
    assert "msg=Photos%20found%20for%20story%202" in r.headers["HX-Redirect"]


# ---------- regenerate ----------


def test_regenerate_keeps_review_state(app: tuple, draft: Path) -> None:
    client, _, _ = app
    bad = wrong_number(draft, 3, "75", "76")
    post(client, f"/issues/{WEEK}/texts", {"s1_en_headline": "Edited one", "s3_en_body": bad})
    [key] = failure_keys(draft)
    post(client, f"/issues/{WEEK}/reviewed", {"key": key, "note": "fine"})
    post(client, f"/issues/{WEEK}/stories/3/regenerate", {})
    c = content(draft)
    heads = [s["headline"] for s in c["en"]["stories"]]
    assert heads == ["Edited one", "Headline here", "Headline here"]
    assert c["reviewed"][0]["note"] == "fine"
    log = (draft / "report.md").read_text("utf-8")
    assert "regenerated story 3" in log and "reviewed, OK" in log


# ---------- export, sent ----------


def test_sent_locks_the_issue(app: tuple, draft: Path) -> None:
    client, _, opened = app
    r = post(client, f"/issues/{WEEK}/sent", {"day": "2026-11-29"})
    assert "Export%20the%20copy%20kit%20first" in r.headers["location"]
    post(client, f"/issues/{WEEK}/export", {})
    post(client, f"/issues/{WEEK}/finder", {})
    assert opened == [kit.kit_dir(_sector(draft), WEEK)]
    post(client, f"/issues/{WEEK}/sent", {"day": "2026-11-29"})
    c = content(draft)
    assert c["status"] == review.SENT and c["sent_at"] == "2026-11-29"
    with connect(_db(draft)) as conn:
        row = conn.execute("SELECT status, sent_at FROM issues").fetchone()
        assert (row["status"], row["sent_at"]) == ("sent", "2026-11-29")
    r = post(client, f"/issues/{WEEK}/texts", {"intro_en": "Changed"})
    assert "can%20no%20longer%20be%20changed" in r.headers["location"]
    assert "Sent in Brevo on 2026-11-29" in client.get(f"/issues/{WEEK}").text


def test_an_edit_after_export_needs_a_new_export(app: tuple, draft: Path) -> None:
    client, _, _ = app
    post(client, f"/issues/{WEEK}/export", {})
    post(client, f"/issues/{WEEK}/texts", {"intro_en": "A new intro"})
    c = content(draft)
    assert c["status"] == review.DRAFT and c["kit_outdated"]
    assert "export the copy kit again" in client.get(f"/issues/{WEEK}").text.lower()


# ---------- schedule ----------


def test_thursday_21_riyadh_in_local_time() -> None:
    now = datetime(2026, 12, 6, 12, 0, tzinfo=ZoneInfo("Asia/Riyadh"))  # a Sunday
    assert install_schedule.local_slot("Asia/Riyadh", ZoneInfo("Asia/Riyadh"), now) == (3, 21, 0)
    assert install_schedule.local_slot("Asia/Riyadh", ZoneInfo("UTC"), now) == (3, 18, 0)
    ny = install_schedule.local_slot("Asia/Riyadh", ZoneInfo("America/New_York"), now)
    assert ny == (3, 13, 0)
    assert install_schedule.local_slot("Asia/Riyadh", ZoneInfo("Pacific/Auckland"), now) == (
        4,
        7,
        0,
    )


def test_launchd_and_task_scheduler_jobs() -> None:
    import plistlib

    data = plistlib.loads(install_schedule.plist("cars", (3, 21, 0)))
    assert data["StartCalendarInterval"] == {"Weekday": 4, "Hour": 21, "Minute": 0}
    assert data["Label"] == "com.naebai.newsinsimple.draft.cars"
    assert data["ProgramArguments"][-3:] == [str(install_schedule.RUNNER), "--sector", "cars"]
    assert data["ProgramArguments"][:2] == ["/usr/bin/caffeinate", "-i"]  # no sleep mid-run
    cmd = install_schedule.schtasks(None, (3, 18, 30))
    assert cmd[cmd.index("/D") + 1] == "THU" and cmd[cmd.index("/ST") + 1] == "18:30"


def test_run_draft_notification() -> None:
    log = Path("data/logs/x.log")
    out = "...\nDraft ready: 2 failures to review\n"
    assert run_draft.outcome(0, out, log) == "Draft ready: 2 failures to review. Open: make review"
    assert run_draft.outcome(0, "Draft ready: 1 failure to review", log).startswith(
        "Draft ready: 1 failure to review"
    )
    assert run_draft.outcome(3, "boom", log) == f"make draft failed (exit 3). Log: {log}"
    calls: list[list[str]] = []
    run_draft.notify('Say "hi"', run=lambda cmd, **_: calls.append(cmd))
    if sys.platform == "darwin":
        assert calls[0][0] == "osascript" and '\\"hi\\"' in calls[0][2]


# ---------- model checks in the background ----------


def test_a_save_queues_the_model_checks_and_export_waits(
    cars: Sector, draft: Path, app: tuple
) -> None:
    content = review.load_content(draft)
    changed = review.save_texts(
        cars, draft, content, {"s2_en_body": wrong_number(draft, 2, "12", "99")}
    )
    assert changed == {2, review.INTRO}  # the intro is checked against the stories
    c = review.load_content(draft)
    assert c["model_checks"]["state"] == "running" and review.model_pending(c) == [0, 2]
    # The code checks already ran: the wrong number is a failure before the model answers.
    assert [(f["check"], f["story"]) for f in c["checks"]["failures"]] == [("numbers", 2)]
    with pytest.raises(review.ReviewError, match="still running for story 2 and the intro"):
        review.export_kit(cars, draft, c)
    page = app[0].get(f"/issues/{WEEK}")  # no worker yet (as after a restart): started now
    assert "Model checks done" in page.text  # sync in tests: it ran at once
    c = review.load_content(draft)
    assert review.model_pending(c) == [] and c["model_checks"]["state"] == "done"
    report = (draft / "report.md").read_text("utf-8")
    assert "model checks for story 2 and the intro: 0 failures" in report


def test_model_checks_replace_only_the_checked_stories_findings(cars: Sector, draft: Path) -> None:
    content = review.load_content(draft)
    content["checks"]["failures"] = [
        {"check": "factcheck", "story": 1, "lang": "en", "message": "old story 1"},
        {"check": "factcheck", "story": 3, "lang": "en", "message": "old story 3"},
    ]
    review.save_content(draft, content)
    review.save_texts(cars, draft, review.load_content(draft), {"s1_en_headline": "New one"})
    msg = review.run_model_checks(cars, draft, LLM())
    assert msg.startswith("Model checks done for story 1")
    left = [f["message"] for f in review.load_content(draft)["checks"]["failures"]]
    assert left == ["old story 3"]  # story 1's old finding went, story 3 kept its own


def test_an_intro_edit_queues_only_the_intro_checks(cars: Sector, draft: Path) -> None:
    content = review.load_content(draft)
    content["checks"]["failures"] = [
        {"check": "intro facts", "story": None, "lang": "en", "message": "old intro"},
        {"check": "factcheck", "story": 1, "lang": "en", "message": "old story 1"},
    ]
    review.save_content(draft, content)
    changed = review.save_texts(cars, draft, review.load_content(draft), {"intro_en": "New"})
    assert changed == {review.INTRO}
    assert review.model_pending(review.load_content(draft)) == [review.INTRO]
    llm = LLM()
    msg = review.run_model_checks(cars, draft, llm)
    assert msg.startswith("Model checks done for the intro")
    assert llm.calls == 3  # the intro's factcheck AR + EN and the comparison
    left = [f["message"] for f in review.load_content(draft)["checks"]["failures"]]
    assert left == ["old story 1"]  # the intro's old finding went, story 1 kept its own


def test_a_new_meme_queues_the_intro_comparison(cars: Sector, draft: Path) -> None:
    content = review.load_content(draft)
    review.pick_meme(cars, draft, content, 1)
    assert review.model_pending(review.load_content(draft)) == [review.INTRO]
    llm = LLM()
    assert review.run_model_checks(cars, draft, llm).startswith("Model checks done for the intro")
    assert llm.calls == 3


def test_a_story_edited_during_its_model_check_is_checked_again(cars: Sector, draft: Path) -> None:
    review.save_texts(cars, draft, review.load_content(draft), {"s2_en_headline": "First edit"})

    class EditsOnce(LLM):
        def generate_json(self, prompt: str, schema: dict[str, Any]) -> str:
            if self.calls == 0:  # the editor saves again while the model works
                review.save_texts(cars, draft, review.load_content(draft),
                                  {"s2_en_headline": "Second edit"})  # fmt: skip
            return super().generate_json(prompt, schema)

    llm = EditsOnce()
    review.run_model_checks(cars, draft, llm)
    assert llm.calls == 12  # story 2 and the intro checked twice: 6 calls for each version
    c = review.load_content(draft)
    assert c["en"]["stories"][1]["headline"] == "Second edit" and review.model_pending(c) == []


def test_failed_model_checks_block_the_export_until_run_again(
    cars: Sector, draft: Path, app: tuple, ready_opened: list[Path]
) -> None:
    client, _, _ = app
    review.save_texts(cars, draft, review.load_content(draft), {"s3_en_headline": "Changed"})

    class Down:
        def generate_json(self, prompt: str, schema: dict[str, Any]) -> str:
            raise httpx.ConnectError("connection refused")

    with pytest.raises(review.ReviewError, match="did not answer"):
        review.run_model_checks(cars, draft, Down())
    c = review.load_content(draft)
    assert c["model_checks"]["state"] == "failed" and review.model_pending(c) == [0, 3]
    r = post(client, f"/issues/{WEEK}/export", {})
    assert "failed%20for%20story%203%20and%20the%20intro" in r.headers["location"]
    page = client.get(f"/issues/{WEEK}").text
    assert "Model checks failed" in page and "Run again" in page
    post(client, f"/issues/{WEEK}/model-checks", {})  # the mocked model answers this time
    assert review.model_pending(review.load_content(draft)) == []
    to = post(client, f"/issues/{WEEK}/export", {}).headers["location"]
    assert to.startswith(f"/issues/{WEEK}/ready?lang=ar&msg=Copy%20kit%20exported")
    ready = kit.ready_dir(cars, WEEK)  # the backup; the app shows its own page instead
    assert ready_opened == [] and (ready / "issue_ar.md").exists()


def test_the_badge_sends_the_panels_when_the_checks_are_over(
    app: tuple, draft: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _, _ = app
    html = client.get(f"/issues/{WEEK}/model-checks").text
    assert 'id="mc"' in html and "Model checks done" in html
    assert '<section id="checks" class="panel" hx-swap-oob="true">' in html
    assert '<section id="kit" class="panel" hx-swap-oob="true">' in html
    c = review.load_content(draft)
    c["model_checks"] = {"state": "running", "pending": [1], "message": "", "at": "x"}
    review.save_content(draft, c)
    # A running worker in a real app: the badge keeps polling and sends no panels.
    monkeypatch.setattr(review_app.Checkers, "alive", lambda self, slug: True)
    html = client.get(f"/issues/{WEEK}/model-checks").text
    assert 'hx-trigger="every 2s"' in html and "hx-swap-oob" not in html


# ---------- Ready to send ----------


def _ready(client: TestClient, lang: str = "ar") -> str:
    r = client.get(f"/issues/{WEEK}/ready?lang={lang}", follow_redirects=False)
    assert r.status_code == 200, r.headers.get("location")
    return r.text


def _save(client: TestClient, field: str, value: str, lang: str = "en") -> str:
    data = {"field": field, "value": value, "lang": lang, "anchor": "x"}
    return post(client, f"/issues/{WEEK}/ready/save", data).headers["location"]


def test_ready_opens_after_export_and_reads_like_the_email(app: tuple, draft: Path) -> None:
    client, _, _ = app
    r = client.get(f"/issues/{WEEK}/ready", follow_redirects=False)
    assert "Export%20the%20copy%20kit%20first" in r.headers["location"]  # not exported yet
    post(client, f"/issues/{WEEK}/export", {})
    c = content(draft)
    ar, en = _ready(client, "ar"), _ready(client, "en")
    assert 'id="email" dir="rtl" lang="ar"' in ar and 'id="email" dir="ltr" lang="en"' in en
    md = (kit.ready_dir(_sector(draft), WEEK) / "issue_en.md").read_text("utf-8")
    subject = md.split("```text\n")[1].split("\n```")[0]
    assert html.escape(subject, quote=False) in en  # the same subject as issue_en.md
    for s in c["en"]["stories"]:
        assert html.escape(s["headline"], quote=False) in en
        assert f'name="field" value="s{s["position"]}_en_body"' in en  # click to edit
    for s in c["ar"]["stories"]:
        assert html.escape(s["headline"], quote=False) in ar
    assert en.count('data-copy-image="') == en.count("download=") >= 6  # logo, 3 cards, ...
    assert re.search(r'download="card_1_en\.(png|jpg)"', en) and 'id="copy-html"' in en
    assert "add images with the image buttons" in en and "Mark as sent" in en
    assert 'id="mc"' in en  # the model checks badge
    for src in re.findall(r'data-copy-image="([^"]+)"', en):
        assert client.get(html.unescape(src)).status_code == 200, src
    assert client.get("/static/ready.js").status_code == 200
    assert client.get("/latest", follow_redirects=False).headers["location"] == (
        f"/issues/{WEEK}/ready"
    )
    assert f'href="/issues/{WEEK}/ready"' in client.get(f"/issues/{WEEK}").text


def test_ready_edits_save_the_draft(app: tuple, draft: Path) -> None:
    client, _, _ = app
    post(client, f"/issues/{WEEK}/export", {})
    to = _save(client, "s1_en_headline", "A sharper headline", "en")
    assert to.startswith(f"/issues/{WEEK}/ready?lang=en&msg=Saved") and "at=x" in to
    c = content(draft)
    assert c["en"]["stories"][0]["headline"] == "A sharper headline"
    assert c["status"] == review.DRAFT and c["kit_outdated"]  # export again before sending
    assert "Export again" in _ready(client, "en")

    _save(client, "subject_en", "Big week for drivers")
    _save(client, "preview_ar", "معاينة قصيرة", "ar")
    _save(client, "footer_en", "You asked for this.")
    c = content(draft)
    assert (c["en"]["subject"], c["ar"]["preview"], c["en"]["footer"]) == (
        "Big week for drivers", "معاينة قصيرة", "You asked for this.")  # fmt: skip
    assert "You asked for this." in client.get(f"/issues/{WEEK}/email/en").text
    log_text = (draft / "report.md").read_text("utf-8")
    assert "edited the subject (en): '(default)' -> 'Big week for drivers'" in log_text
    assert "follows%20the%20default%20again" in _save(client, "subject_en", "")
    assert "subject" not in content(draft)["en"]

    _save(client, "meme_top_ar", "سطر جديد", "ar")
    c = content(draft)
    assert c["ar"]["meme"]["top_text"] == "سطر جديد" and c["meme_custom"]
    assert c["en"]["meme"]["top_text"]  # the other captions are kept
    assert "Unknown%20text" in _save(client, "price_en", "x")

    post(client, f"/issues/{WEEK}/ready/export", {"lang": "en"})
    md = (kit.ready_dir(_sector(draft), WEEK) / "issue_en.md").read_text("utf-8")
    assert "A sharper headline" in md and "You asked for this." in md


def test_mark_as_sent_from_ready_locks_it(app: tuple, draft: Path) -> None:
    client, _, _ = app
    post(client, f"/issues/{WEEK}/export", {})
    to = post(client, f"/issues/{WEEK}/ready/sent", {"day": "2026-11-29", "lang": "en"})
    assert to.headers["location"].startswith(f"/issues/{WEEK}/ready?lang=en&msg=Marked")
    assert content(draft)["status"] == review.SENT
    page = _ready(client, "en")
    assert "Sent on 2026-11-29" in page and "rb-form" not in page and "Copy image" in page
    assert "can%20no%20longer" in _save(client, "subject_en", "Too late")


# ---------- Desktop launcher ----------


def test_launcher_runs_the_open_script(tmp_path: Path) -> None:
    import make_launcher

    script = make_launcher.applescript(Path('/x/my "repo"/open_review.sh'))
    assert 'quoted form of "/x/my \\"repo\\"/open_review.sh"' in script
    assert "display dialog" in script  # a failed start is shown, not silent
    calls: list[list[str]] = []
    old = tmp_path / make_launcher.NAME
    old.mkdir()
    (old / "stale").write_text("x")
    make_launcher.build(old, run=lambda cmd, check: calls.append(cmd))
    assert not old.exists() and calls[0][:3] == ["osacompile", "-o", str(old)]
    sh = make_launcher.SCRIPT.read_text("utf-8")
    assert "make review" in sh and '"$URL/latest"' in sh and "127.0.0.1:8000" in sh
