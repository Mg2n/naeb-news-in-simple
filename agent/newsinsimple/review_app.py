"""The review app: read, fix and approve a draft, then export the copy kit (make review).

    python -m newsinsimple.review_app [--sector ID] [--port 8000]

Runs on 127.0.0.1 only (never on a network address). Pages:
    /                       the sector's issues with their status (draft, kit exported, sent)
    /issues/<slug>          one issue: checks, both emails side by side, edits, meme and photo
                            pickers, Export copy kit, Mark as sent in Brevo

It never sends or publishes anything and calls no email API: the founder pastes the exported
kit into Brevo by hand. The work itself is in review.py; this file is the web part. Slow steps
that call the model (Regenerate story, Find photos again) run in the background, one per issue
at a time; the page shows them and reloads when they finish.
"""

from __future__ import annotations

import argparse
import logging
import mimetypes
import sys
import threading
import traceback
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape

from newsinsimple import kit, mishwar, photos, review
from newsinsimple.brand import load_brand
from newsinsimple.build_email import BuildError, environment, render_email
from newsinsimple.cards import LANGS, CardError, existing_card
from newsinsimple.config import REPO_ROOT, load_settings
from newsinsimple.ollama import LLM, Ollama
from newsinsimple.review import ReviewError
from newsinsimple.sector import Sector, SectorError, load_active

log = logging.getLogger("review_app")

HOST = "127.0.0.1"  # local only
TEMPLATES = REPO_ROOT / "agent" / "templates" / "review"
STATIC = REPO_ROOT / "agent" / "assets" / "review"
FONTS = REPO_ROOT / "agent" / "assets" / "fonts"


@dataclass
class Job:
    kind: str  # "regenerate" or "photos"
    story: int
    state: str = "running"  # running, done, failed
    message: str = ""


@dataclass
class Jobs:
    """Background model steps, at most one per issue. sync=True runs them at once (tests)."""

    sync: bool = False
    by_slug: dict[str, Job] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def running(self, slug: str) -> Job | None:
        job = self.by_slug.get(slug)
        return job if job and job.state == "running" else None

    def start(self, slug: str, job: Job, work: Callable[[], None]) -> None:
        with self.lock:
            if self.running(slug):
                raise ReviewError("Wait for the step that is running to finish.")
            self.by_slug[slug] = job

        def run() -> None:
            try:
                work()
                job.state = "done"
            except ReviewError as e:
                job.state, job.message = "failed", str(e)
            except Exception as e:  # noqa: BLE001 - shown to the editor, logged in full
                log.error("%s story %d failed:\n%s", job.kind, job.story, traceback.format_exc())
                job.state, job.message = "failed", f"{e.__class__.__name__}: {e}"

        if self.sync:
            run()
        else:
            threading.Thread(target=run, daemon=True).start()


@dataclass
class Checkers:
    """One model-check worker per issue (review.run_model_checks on a thread). A save that
    queues stories while a worker runs is picked up by that worker. sync=True: inline (tests)."""

    sync: bool = False
    threads: dict[str, threading.Thread] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def alive(self, slug: str) -> bool:
        t = self.threads.get(slug)
        return bool(t and t.is_alive())

    def kick(self, slug: str, run: Callable[[], None], more: Callable[[], bool]) -> None:
        """Start the worker unless one runs. `run` clears the queue; `more` says if stories
        were queued again after it last looked (then it runs once more)."""
        with self.lock:
            if self.alive(slug):
                return

            def loop() -> None:
                while True:
                    try:
                        run()
                    except Exception:  # noqa: BLE001 - saved as state "failed" by run()
                        log.error("model checks for %s failed:\n%s", slug, traceback.format_exc())
                        with self.lock:
                            self.threads.pop(slug, None)
                        return
                    with self.lock:
                        if not more():
                            self.threads.pop(slug, None)
                            return

            if self.sync:
                self.threads.pop(slug, None)
                try:
                    run()
                except Exception:  # noqa: BLE001
                    log.error("model checks for %s failed:\n%s", slug, traceback.format_exc())
                return
            t = threading.Thread(target=loop, daemon=True)
            self.threads[slug] = t
            t.start()


def templates() -> Environment:
    env = Environment(
        loader=FileSystemLoader(TEMPLATES),
        autoescape=select_autoescape(["html", "j2"]),
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.filters["q"] = lambda s: quote(str(s), safe="")
    env.globals["status_label"] = review.STATUS_LABEL
    return env


def create_app(
    sector: Sector,
    llm: Callable[[], LLM] | None = None,
    status_of: Any = None,
    sync_jobs: bool = False,
    photo_client: Any = None,
    finder: Callable[[Path], None] = review.show_in_finder,
    opener: Callable[[Path], None] | None = None,
) -> FastAPI:
    """The app for one sector. llm makes the model client (Ollama by default); the rest is for
    tests: status_of (link checks when regenerating), sync_jobs, photo_client, finder, opener
    (what opens ready/<slug>/ after an export; kit.open_ready by default)."""
    app = FastAPI(title="News In Simple review", docs_url=None, redoc_url=None, openapi_url=None)
    env = templates()
    jobs = Jobs(sync=sync_jobs)
    checkers = Checkers(sync=sync_jobs)
    # One change to an issue's files at a time. Re-entrant: a sync model check (tests) runs
    # inside the save that queued it.
    edit_lock = threading.RLock()
    make_llm = llm or (lambda: Ollama(load_settings()))

    def issue(slug: str) -> tuple[Path, dict[str, Any]]:
        out_dir = sector.output_dir / slug
        if not (out_dir / "content.json").exists() or "/" in slug or ".." in slug:
            raise HTTPException(404, f"No draft {slug}")
        return out_dir, review.load_content(out_dir)

    def ensure_images(slug: str, out_dir: Path, content: dict[str, Any]) -> None:
        """Draw the cards, meme and logo when a draft has none yet (a fresh make draft)."""
        if review.images_missing(out_dir, content) and not jobs.running(slug):
            with edit_lock:
                review.rebuild_images(sector, out_dir, content)

    def start_model_checks(slug: str) -> None:
        out_dir = sector.output_dir / slug

        def run() -> None:
            review.run_model_checks(sector, out_dir, make_llm(), edit_lock)

        def more() -> bool:
            content = review.load_content(out_dir)
            state = review.model_state(content).get("state")
            return bool(review.model_pending(content)) and state != "failed"

        checkers.kick(slug, run, more)

    def model_checks_ctx(slug: str, content: dict[str, Any]) -> dict[str, Any]:
        """The badge's state. A queue with no worker (the app restarted) is started again."""
        state = review.model_state(content)
        pending = review.model_pending(content)
        if pending and state.get("state") == "running" and not checkers.alive(slug):
            start_model_checks(slug)
            content.update(review.load_content(sector.output_dir / slug))
            state, pending = review.model_state(content), review.model_pending(content)
        running = bool(pending) and state.get("state") == "running"
        failed = bool(pending) and state.get("state") == "failed"
        return {"mc": state, "mc_pending": pending, "mc_label": review.pending_label(pending),
                "mc_running": running, "mc_failed": failed}  # fmt: skip

    def issue_ctx(slug: str, out_dir: Path, content: dict[str, Any]) -> dict[str, Any]:
        """What the issue page and its partials (_checks, _kit, _model_checks) need."""
        status = review.status(content)
        job = jobs.by_slug.get(slug)
        busy = job is not None and job.state == "running"
        locked = status == review.SENT
        mc = model_checks_ctx(slug, content)
        return {
            "c": content,
            "slug": slug,
            "status": status,
            "locked": locked,
            "busy": busy,
            "off": "disabled" if (locked or busy) else "",
            "job": job,
            "failures": review.failures(content),
            "open_count": len(review.open_failures(content)),
            "warnings": content.get("checks", {}).get("warnings") or [],
            "kit_files": review.kit_files(sector, slug) if content.get("kit_exported_at") else [],
            "kit_path": str(kit.kit_dir(sector, slug)),
            "today": date.today().isoformat(),
            **mc,
        }

    def page(name: str, **ctx: Any) -> HTMLResponse:
        return HTMLResponse(env.get_template(name).render(sector=sector, **ctx))

    def back(slug: str, msg: str = "", error: str = "", anchor: str = "") -> RedirectResponse:
        """Back to the issue page with the outcome; `at` scrolls to the part that changed."""
        params = [("msg", msg), ("error", error), ("at", anchor)]
        q = "&".join(f"{k}={quote(v)}" for k, v in params if v)
        return RedirectResponse(f"/issues/{slug}{'?' + q if q else ''}", 303)

    def change(slug: str, anchor: str, work: Callable[[Path, dict[str, Any]], str]) -> Response:
        """Run one change to an issue and go back to its page with the outcome."""
        if jobs.running(slug):
            return back(slug, error="A model step is still running: wait for it.", anchor=anchor)
        with edit_lock:
            out_dir, content = issue(slug)
            try:
                return back(slug, msg=work(out_dir, content), anchor=anchor)
            except (ReviewError, BuildError, CardError) as e:
                return back(slug, error=str(e), anchor=anchor)

    # ---------- pages ----------

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        return page("list.html.j2", issues=review.issues(sector))

    @app.get("/issues/{slug}", response_class=HTMLResponse)
    def issue_page(slug: str, msg: str = "", error: str = "", at: str = "") -> HTMLResponse:
        out_dir, content = issue(slug)
        ensure_images(slug, out_dir, content)
        return page(
            "issue.html.j2",
            **issue_ctx(slug, out_dir, content),
            photos=review.photo_entries(out_dir, content),
            log_lines=review.review_log(out_dir)[-12:],
            msg=msg,
            error=error,
            at=at,
            templates=sector.meme_templates,
            langs=LANGS,
        )

    @app.get("/issues/{slug}/model-checks", response_class=HTMLResponse)
    def model_checks(slug: str) -> HTMLResponse:
        """Polled by the badge while the model checks run. When they are over it also sends
        the checks and kit panels (htmx out-of-band swaps), so the page needs no reload."""
        out_dir, content = issue(slug)
        ctx = issue_ctx(slug, out_dir, content)
        html = env.get_template("_model_checks.html.j2").render(sector=sector, **ctx)
        if not ctx["mc_running"]:
            for name in ("_checks.html.j2", "_kit.html.j2"):
                part = env.get_template(name).render(sector=sector, oob=True, **ctx)
                html += part
        return HTMLResponse(html)

    @app.post("/issues/{slug}/model-checks")
    def model_checks_again(slug: str) -> Response:
        def work(out_dir: Path, content: dict[str, Any]) -> str:
            review.retry_model_checks(out_dir, content)
            start_model_checks(slug)
            return "Model checks started again."

        return change(slug, "checks", work)

    @app.get("/issues/{slug}/job", response_class=HTMLResponse)
    def job_status(slug: str) -> Response:
        """Polled by the page while a model step runs; sends the page back when it is done."""
        job = jobs.by_slug.get(slug)
        if job is not None and job.state == "running":
            return page("_job.html.j2", slug=slug, job=job)
        at = f"story-{job.story}" if job else ""
        if job is None or job.state == "done":
            what = {"photos": "Photos found", "regenerate": "Story regenerated"}
            done = f"{what.get(job.kind, 'Done')} for story {job.story}." if job else ""
            url = back(slug, msg=done, anchor=at).headers["location"]
        else:
            url = back(slug, error=job.message, anchor=at).headers["location"]
        return Response(status_code=200, headers={"HX-Redirect": url})

    # ---------- the emails and their images ----------

    @app.get("/issues/{slug}/email/{lang}", response_class=HTMLResponse)
    def email(slug: str, lang: str) -> HTMLResponse:
        """The email as the kit's email_<lang>.html shows it, images from this draft."""
        if lang not in LANGS:
            raise HTTPException(404)
        out_dir, content = issue(slug)
        ensure_images(slug, out_dir, content)
        brand = load_brand(sector.pack_dir)
        prev = kit.previous_issue(sector, slug)
        ctx = kit.kit_context(content, lang, brand, sector, out_dir, prev[1] if prev else None)
        html = render_email(environment(), ctx)
        base = f'<base href="/issues/{slug}/kitview/">'
        return HTMLResponse(html.replace("<head>", f"<head>{base}", 1))

    @app.get("/issues/{slug}/kitview/{lang}/{name}")
    def kit_image(slug: str, lang: str, name: str) -> FileResponse:
        """The images the kit will hold, at the paths the kit email uses (ar/card_1.jpg ...)."""
        out_dir, content = issue(slug)
        if lang not in LANGS:
            raise HTTPException(404)
        ensure_images(slug, out_dir, content)
        path = _kit_image_path(sector, out_dir, content, lang, name)
        if path is None or not path.exists():
            raise HTTPException(404)
        return FileResponse(path, headers={"Cache-Control": "no-store"})

    @app.get("/issues/{slug}/photo/{name}")
    def photo_file(slug: str, name: str) -> FileResponse:
        out_dir, _ = issue(slug)
        path = photos.photos_path(out_dir).parent / name
        if "/" in name or ".." in name or not path.is_file():
            raise HTTPException(404)
        return FileResponse(path)

    @app.get("/issues/{slug}/card/{n}/{lang}")
    def card_file(slug: str, n: int, lang: str) -> FileResponse:
        out_dir, _ = issue(slug)
        path = existing_card(out_dir, n, lang)
        if lang not in LANGS or not path.exists():
            raise HTTPException(404)
        return FileResponse(path, headers={"Cache-Control": "no-store"})

    @app.get("/issues/{slug}/kit/{path:path}")
    def kit_file(slug: str, path: str) -> FileResponse:
        issue(slug)
        root = kit.kit_dir(sector, slug).resolve()
        target = (root / path).resolve()
        if root not in target.parents or not target.is_file():
            raise HTTPException(404)
        media = "text/plain; charset=utf-8" if target.suffix == ".md" else None
        media = media or mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        return FileResponse(target, media_type=media)

    @app.get("/static/{name}")
    def static(name: str) -> FileResponse:
        for folder in (STATIC, FONTS):
            path = folder / name
            if "/" not in name and path.is_file():
                return FileResponse(path, headers={"Cache-Control": "max-age=3600"})
        raise HTTPException(404)

    # ---------- changes ----------

    @app.post("/issues/{slug}/texts")
    async def save_texts(slug: str, request: Request) -> Response:
        form = {k: str(v) for k, v in (await request.form()).items()}
        anchor = form.pop("anchor", "")

        def work(out_dir: Path, content: dict[str, Any]) -> str:
            changed = review.save_texts(sector, out_dir, content, form)
            what = review.pending_label(sorted(changed)) or "nothing new"
            if changed:
                start_model_checks(slug)
                return (f"Saved {what}; the code checks ran and the cards were rebuilt. The model "
                        "checks run in the background (see the badge).")  # fmt: skip
            return f"Saved {what}; the checks ran again."

        return change(slug, anchor, work)

    @app.post("/issues/{slug}/reviewed")
    def reviewed_ok(slug: str, key: str = Form(...), note: str = Form("")) -> Response:
        def work(out_dir: Path, content: dict[str, Any]) -> str:
            review.mark_reviewed(out_dir, content, key, note)
            return "Marked reviewed, OK (logged in report.md)."

        return change(slug, "checks", work)

    @app.post("/issues/{slug}/meme")
    async def meme(slug: str, request: Request) -> Response:
        form = {k: str(v) for k, v in (await request.form()).items()}

        def work(out_dir: Path, content: dict[str, Any]) -> str:
            if form.get("option", "") != "":
                review.pick_meme(sector, out_dir, content, int(form["option"]))
                start_model_checks(slug)
                return f"Meme option {int(form['option']) + 1} picked; the meme was redrawn."
            review.custom_meme(sector, out_dir, content, form.get("template", ""), form)
            start_model_checks(slug)
            return "Your meme captions were saved; the meme was redrawn."

        return change(slug, "meme", work)

    @app.post("/issues/{slug}/photos/{n}/pick")
    def pick_photo(slug: str, n: int, choice: str = Form(...)) -> Response:
        def work(out_dir: Path, content: dict[str, Any]) -> str:
            index = None if choice == "none" else int(choice)
            review.pick_photo(sector, out_dir, content, n, index)
            what = "No photo: plain card" if index is None else "Photo chosen"
            return f"{what} for story {n}; its cards were rebuilt."

        return change(slug, f"story-{n}", work)

    @app.post("/issues/{slug}/photos/{n}/find")
    def find_photos(slug: str, n: int, subject: str = Form("")) -> Response:
        out_dir, content = issue(slug)
        try:
            review._not_sent(content)
            jobs.start(
                slug,
                Job("photos", n),
                lambda: _locked(edit_lock, lambda: review.find_photos(
                    sector, out_dir, review.load_content(out_dir), n, subject, make_llm(),
                    photo_client)),
            )  # fmt: skip
        except ReviewError as e:
            return back(slug, error=str(e), anchor=f"story-{n}")
        return back(slug, msg=f"Finding photos for story {n}…", anchor=f"story-{n}")

    @app.post("/issues/{slug}/stories/{n}/regenerate")
    def regenerate(slug: str, n: int) -> Response:
        out_dir, content = issue(slug)
        try:
            review._not_sent(content)
            jobs.start(
                slug,
                Job("regenerate", n),
                lambda: _locked(edit_lock, lambda: review.regenerate_story(
                    sector, out_dir, n, make_llm(), status_of)),
            )  # fmt: skip
        except ReviewError as e:
            return back(slug, error=str(e), anchor=f"story-{n}")
        return back(slug, msg=f"Regenerating story {n}…", anchor=f"story-{n}")

    @app.post("/issues/{slug}/export")
    def export(slug: str) -> Response:
        def work(out_dir: Path, content: dict[str, Any]) -> str:
            folder = review.export_kit(sector, out_dir, content)
            ready = kit.ready_dir(sector, content["slug"])
            (opener or kit.open_ready)(ready)
            return f"Copy kit exported to {folder}; ready to send: {ready}"

        return change(slug, "kit", work)

    @app.post("/issues/{slug}/sent")
    def sent(slug: str, day: str = Form(...)) -> Response:
        def work(out_dir: Path, content: dict[str, Any]) -> str:
            review.mark_sent(sector, out_dir, content, day)
            return f"Marked as sent in Brevo on {day}."

        return change(slug, "kit", work)

    @app.post("/issues/{slug}/finder")
    def open_folder(slug: str) -> Response:
        issue(slug)
        folder = kit.kit_dir(sector, slug)
        if not folder.exists():
            return back(slug, error="Export the copy kit first.", anchor="kit")
        try:
            finder(folder)
        except (ReviewError, OSError) as e:
            return back(slug, error=str(e), anchor="kit")
        return back(slug, msg=f"Opened {folder}", anchor="kit")

    return app


def _locked(lock: threading.RLock, work: Callable[[], None]) -> None:
    with lock:
        work()


def _kit_image_path(
    sector: Sector, out_dir: Path, content: dict[str, Any], lang: str, name: str
) -> Path | None:
    """Where the draft keeps the image the kit will call <lang>/<name>."""
    if name.startswith("card_"):
        n = name.removeprefix("card_").split(".")[0]
        return existing_card(out_dir, int(n), lang) if n.isdigit() else None
    if name in ("meme.png", "logo.png"):
        return out_dir / f"{name[:-4]}_{lang}.png"
    if name in ("mishwar.png", "last_week_solution.png"):
        return _puzzle_image(sector, out_dir, content, lang, name)
    return None


def _puzzle_image(
    sector: Sector, out_dir: Path, content: dict[str, Any], lang: str, name: str
) -> Path | None:
    """This week's puzzle, or last week's solved, drawn once into review/ for the preview."""
    folder = out_dir / "review" / lang
    target = folder / name
    if target.exists():
        return target
    brand = load_brand(sector.pack_dir)
    title = brand.puzzle_text("name", lang)
    if name == "mishwar.png":
        p, number = mishwar.generate(sector.id, content["slug"]), int(content["issue_number"])
        play, _ = mishwar.save_images(p, title, number, lang, brand, sector.pack_dir, folder)
        return play
    prev = kit.previous_issue(sector, content["slug"])
    if prev is None:
        return None
    p = mishwar.generate(sector.id, prev[0])
    _, solved = mishwar.save_images(p, title, prev[1], lang, brand, sector.pack_dir, folder / "p")
    solved.replace(target)
    return target


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--sector", help="sector id (default: SECTOR from .env)")
    ap.add_argument("--port", type=int, default=8000)
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")
    try:
        sector = load_active(args.sector)
    except SectorError as e:
        log.error("%s", e)
        return 1
    import uvicorn

    print(f"Review app for {sector.id}: http://{HOST}:{args.port}  (Ctrl+C to stop)")
    uvicorn.run(create_app(sector), host=HOST, port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    sys.exit(main())
