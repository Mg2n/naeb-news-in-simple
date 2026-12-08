"""The copy kit: everything needed to paste one issue into Brevo by hand (make kit).

    python -m newsinsimple.kit [--slug YYYY-MM-DD] [--sector ID]

Writes data/<sector>/kits/<slug>/:
    ar/ and en/     card_1 .. card_3 (.jpg on a photo, else .png), meme.png, mishwar.png,
                    logo.png, last_week_solution.png (when there was a puzzle last week) and kit.md:
                    subject, preview text, intro, each story (headline, body, source name and
                    link), meme caption, the puzzle text and the footer line, one block each
    email_ar.html   the email as it should look, with images from ar/ and en/ next to it
    email_en.html
    ar.zip, en.zip  each language folder, zipped
    next_week/      this week's puzzle solved, per language (it goes in next week's kit)

The images are rebuilt from content.json first (as make build does). The kit is rebuilt from
scratch each time. Nothing is sent or published.
"""

from __future__ import annotations

import argparse
import html
import json
import shutil
import subprocess
import sys
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import httpx
from jinja2 import Environment

from newsinsimple import mishwar
from newsinsimple.brand import Brand, BrandError, load_brand
from newsinsimple.build_email import (
    BuildError,
    context,
    draft_slugs,
    email_problems,
    environment,
    load_issue,
    longdate,
    render_email,
)
from newsinsimple.cards import LANGS, CardError, build_images, existing_card
from newsinsimple.sector import Sector, SectorError

BREVO_UNSUBSCRIBE = "{{ unsubscribe }}"  # Brevo's own unsubscribe-link tag


READY_LABELS = {
    "ar": {"subject": "عنوان الرسالة (Subject)", "preview": "نص المعاينة (Preview text)"},
    "en": {"subject": "Subject", "preview": "Preview text"},
}


def ready_dir(sector: Sector, slug: str) -> Path:
    """ready/<slug>/ next to the data folder (the repo root by default): the issue in each
    language as one Markdown file that reads like the email, with its images beside it."""
    return sector.data_dir.parent.parent / "ready" / slug


def ready_image_names(lang: str, folder: Path) -> dict[str, str]:
    """Kit image name in <lang>/ -> its name in ready/<slug>/ (both languages share the folder,
    so each name ends in _<lang>)."""
    return {p.name: f"{p.stem}_{lang}{p.suffix}" for p in sorted(folder.iterdir()) if p.is_file()
            and p.suffix in (".png", ".jpg")}  # fmt: skip


def issue_parts(
    env: Environment, ctx: dict[str, Any], image: Callable[[str], str] = lambda p: p
) -> dict[str, Any]:
    """Everything the issue shows, top to bottom, for issue_<lang>.md and the review app's
    Ready to send page. `image` maps each kit image path (ar/card_1.jpg) to where it is read."""
    lang = ctx["lang"]
    keys = ("issue_label", "source_label", "meme_title", "meme_alt", "footer_why", "unsub_label",
            "made_by")  # fmt: skip
    words = _words(env, ctx, keys)
    if ctx["puzzle"].get("solution"):
        words["solution_title"] = _block(env, lang, "solution_title", ctx)
    puzzle = {**ctx["puzzle"], "image": image(ctx["puzzle"]["image"])}
    if puzzle.get("solution"):
        puzzle["solution"] = {**puzzle["solution"], "image": image(puzzle["solution"]["image"])}
    return {
        **ctx,
        "stories": [{**s, "image": image(s["image"])} for s in ctx["stories"]],
        "puzzle": puzzle,
        "logo": image(ctx["logo"]),
        "meme": {**ctx["meme"], "image": image(ctx["meme"]["image"])},
        "words": words,
        "labels": READY_LABELS[lang],
        "subject": subject_line(ctx, words["issue_label"]),
        "preview": preview_text(ctx),
        "date": longdate(ctx["slug"], lang),
        "brevo_unsubscribe": BREVO_UNSUBSCRIBE,
    }


def issue_markdown(env: Environment, ctx: dict[str, Any], names: dict[str, str]) -> str:
    """The issue as it reads in the email, top to bottom, with `names` for the image files."""
    parts = issue_parts(env, ctx, lambda path: names[Path(path).name])
    return env.overlay(autoescape=False).get_template("issue.md.j2").render(**parts)


REVIEW_URL = "http://127.0.0.1:8000"


def open_after_export(folder: Path, slug: str, run: Callable[..., Any] = subprocess.Popen) -> None:
    """make kit: the review app's Ready to send page when the app is running, else the ready/
    folder and issue_ar.md (the backup)."""
    try:
        up = httpx.get(f"{REVIEW_URL}/", timeout=1).status_code == 200
    except httpx.HTTPError:
        up = False
    if up:
        import webbrowser

        webbrowser.open(f"{REVIEW_URL}/issues/{slug}/ready")
    else:
        open_ready(folder, run)


def open_ready(folder: Path, run: Callable[..., Any] = subprocess.Popen) -> None:
    """Open ready/<slug>/ in the file manager and issue_ar.md in the default Markdown app."""
    md = folder / "issue_ar.md"
    if sys.platform == "darwin":
        run(["open", str(folder)])
        run(["open", str(md)])
    elif sys.platform == "win32":
        run(["explorer", str(folder)])
        run(["cmd", "/c", "start", "", str(md)])
    elif shutil.which("xdg-open"):
        run(["xdg-open", str(folder)])
        run(["xdg-open", str(md)])


def kit_dir(sector: Sector, slug: str) -> Path:
    return sector.data_dir / "kits" / slug


def previous_issue(sector: Sector, slug: str) -> tuple[str, int] | None:
    """(slug, issue number) of the latest draft before this one, for last week's solution."""
    earlier = [s for s in draft_slugs(sector.output_dir) if s < slug]
    if not earlier:
        return None
    prev = earlier[-1]
    content = json.loads((sector.output_dir / prev / "content.json").read_text("utf-8"))
    return prev, int(content["issue_number"])


def _block(env: Environment, lang: str, name: str, ctx: dict[str, Any]) -> str:
    """One {% block %} of email_<lang>.html.j2 as plain text, so the kit and email use the same
    words."""
    tpl = env.get_template(f"email_{lang}.html.j2")
    return html.unescape("".join(tpl.blocks[name](tpl.new_context(ctx))).strip())


def subject_line(ctx: dict[str, Any], issue_label: str) -> str:
    """The editor's subject (Ready to send page), else "<issue label>: <first headline>"."""
    return ctx.get("subject") or f"{issue_label}: {ctx['stories'][0]['headline']}"


def preview_text(ctx: dict[str, Any]) -> str:
    """The line inbox lists show after the subject: the editor's, else the other headlines."""
    return ctx.get("preview") or " · ".join(s["headline"] for s in ctx["stories"][1:])


def _words(env: Environment, ctx: dict[str, Any], keys: tuple[str, ...]) -> dict[str, str]:
    """The email's fixed words (template blocks), with the editor's footer line if set."""
    words = {k: _block(env, ctx["lang"], k, ctx) for k in keys}
    if ctx.get("footer") and "footer_why" in words:
        words["footer_why"] = ctx["footer"]
    return words


def kit_markdown(env: Environment, ctx: dict[str, Any], has_solution: bool) -> str:
    lang = ctx["lang"]
    words = _words(env, ctx, ("issue_label", "source_label", "meme_title", "footer_why", "made_by"))
    if has_solution:
        words["solution_title"] = _block(env, lang, "solution_title", ctx)
    # Markdown, not HTML: no escaping (a source link keeps its "&").
    return (
        env.overlay(autoescape=False)
        .get_template("kit.md.j2")
        .render(
            **{
                **ctx,
                "words": words,
                "subject": subject_line(ctx, words["issue_label"]),
                "preview": preview_text(ctx),
                "date": longdate(ctx["slug"], lang),
                "has_solution": has_solution,
                "brevo_unsubscribe": BREVO_UNSUBSCRIBE,
            }
        )
    )


def kit_context(
    content: dict[str, Any],
    lang: str,
    brand: Brand,
    sector: Sector,
    out_dir: Path,
    solution: int | None,
) -> dict[str, Any]:
    """Email values with every image pointing into the <lang>/ folder and no website links."""
    ctx = context(content, lang, brand, "", lang, sector.id, out_dir)
    for s in ctx["stories"]:
        s["image"] = f"{lang}/card_{s['position']}{Path(s['image']).suffix}"
    ctx["meme"]["image"] = f"{lang}/meme.png"
    ctx["logo"] = f"{lang}/logo.png"
    ctx["web_url"] = None
    ctx["puzzle"]["url"] = None
    ctx["puzzle"]["image"] = f"{lang}/mishwar.png"
    if solution is not None:
        ctx["puzzle"]["solution"] = {"image": f"{lang}/last_week_solution.png", "number": solution}
    ctx["unsubscribe_url"] = BREVO_UNSUBSCRIBE
    return ctx


def build_kit(sector: Sector, out_dir: Path, content: dict[str, Any]) -> Path:
    """Write the kit for one issue. Returns its folder. Raises BuildError if an email fails a
    check."""
    slug = content["slug"]
    number = int(content["issue_number"])
    brand = load_brand(sector.pack_dir)
    build_images(content, sector.pack_dir, brand, out_dir)

    kit = kit_dir(sector, slug)
    if kit.exists():
        shutil.rmtree(kit)
    kit.mkdir(parents=True)
    ready = ready_dir(sector, slug)
    if ready.exists():
        shutil.rmtree(ready)
    ready.mkdir(parents=True)
    puzzle = mishwar.generate(sector.id, slug)
    prev = previous_issue(sector, slug)
    env = environment()
    problems: list[str] = []
    for lang in LANGS:
        folder = kit / lang
        folder.mkdir()
        for story in content[lang]["stories"]:
            n = int(story["position"])
            card = existing_card(out_dir, n, lang)
            shutil.copy(card, folder / f"card_{n}{card.suffix}")
        shutil.copy(out_dir / f"meme_{lang}.png", folder / "meme.png")
        shutil.copy(out_dir / f"logo_{lang}.png", folder / "logo.png")
        name = brand.puzzle_text("name", lang)
        play, solved = mishwar.save_images(
            puzzle, name, number, lang, brand, sector.pack_dir, kit / "next_week" / lang
        )
        shutil.move(play, folder / "mishwar.png")
        shutil.move(solved, kit / "next_week" / f"mishwar_solution_{lang}.png")
        if prev:
            prev_slug, prev_number = prev
            p_prev = mishwar.generate(sector.id, prev_slug)
            _, last = mishwar.save_images(
                p_prev, name, prev_number, lang, brand, sector.pack_dir, kit / "_tmp" / lang
            )
            shutil.move(last, folder / "last_week_solution.png")

        ctx = kit_context(content, lang, brand, sector, out_dir, prev[1] if prev else None)
        email = render_email(env, ctx)
        problems += email_problems(email, lang, BREVO_UNSUBSCRIBE)
        (kit / f"email_{lang}.html").write_text(email, encoding="utf-8")
        (folder / "kit.md").write_text(kit_markdown(env, ctx, prev is not None), encoding="utf-8")
        names = ready_image_names(lang, folder)
        for kit_name, ready_name in names.items():
            shutil.copy(folder / kit_name, ready / ready_name)
        (ready / f"issue_{lang}.md").write_text(issue_markdown(env, ctx, names), encoding="utf-8")
        shutil.make_archive(str(kit / lang), "zip", root_dir=kit, base_dir=lang)
    for leftover in ("_tmp", "next_week/ar", "next_week/en"):
        shutil.rmtree(kit / leftover, ignore_errors=True)
    if problems:
        raise BuildError("\n".join(f"  - {p}" for p in problems))
    return kit


def next_sunday(slug: str) -> str:
    return (date.fromisoformat(slug) + timedelta(days=7)).isoformat()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--slug", help="issue slug YYYY-MM-DD (default: the latest draft)")
    ap.add_argument("--sector", help="sector id (default: SECTOR from .env)")
    args = ap.parse_args(argv)
    try:
        sector, out_dir, content = load_issue(args.sector, args.slug)
        print(f"Building the {sector.id} copy kit for {content['slug']}")
        kit = build_kit(sector, out_dir, content)
    except BuildError as e:
        print(f"FAIL email checks:\n{e}", file=sys.stderr)
        return 1
    except (CardError, BrandError, SectorError, FileNotFoundError) as e:
        print(f"ERROR {e}", file=sys.stderr)
        return 1
    for p in sorted(kit.rglob("*")):
        if p.is_file():
            print(f"  {p.stat().st_size / 1024:>7.1f} KB  {p.relative_to(kit)}")
    print(f"Kit ready: {kit}")
    print(f"next_week/ holds this puzzle's solution for the {next_sunday(content['slug'])} kit.")
    ready = ready_dir(sector, content["slug"])
    print(f"Ready to send: {ready}/issue_ar.md and issue_en.md")
    open_after_export(ready, content["slug"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
