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
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from jinja2 import Environment

from newsinsimple import mishwar
from newsinsimple.brand import Brand, BrandError, load_brand
from newsinsimple.build_email import (
    BuildError,
    context,
    email_problems,
    environment,
    load_issue,
    longdate,
    render_email,
)
from newsinsimple.cards import LANGS, CardError, build_images, existing_card
from newsinsimple.sector import Sector, SectorError

BREVO_UNSUBSCRIBE = "{{ unsubscribe }}"  # Brevo's own unsubscribe-link tag


def kit_dir(sector: Sector, slug: str) -> Path:
    return sector.data_dir / "kits" / slug


def previous_issue(sector: Sector, slug: str) -> tuple[str, int] | None:
    """(slug, issue number) of the latest draft before this one, for last week's solution."""
    earlier = sorted(
        p.parent.name for p in sector.output_dir.glob("*/content.json") if p.parent.name < slug
    )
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
    return f"{issue_label}: {ctx['stories'][0]['headline']}"


def preview_text(ctx: dict[str, Any]) -> str:
    """The line inbox lists show after the subject: the other headlines."""
    return " · ".join(s["headline"] for s in ctx["stories"][1:])


def kit_markdown(env: Environment, ctx: dict[str, Any], has_solution: bool) -> str:
    lang = ctx["lang"]
    words = {
        k: _block(env, lang, k, ctx)
        for k in ("issue_label", "source_label", "meme_title", "footer_why", "made_by")
    }
    if has_solution:
        words["solution_title"] = _block(env, lang, "solution_title", ctx)
    # Markdown, not HTML: no escaping (a source link keeps its "&").
    return (
        env.overlay(autoescape=False)
        .get_template("kit.md.j2")
        .render(
            **ctx,
            words=words,
            subject=subject_line(ctx, words["issue_label"]),
            preview=preview_text(ctx),
            date=longdate(ctx["slug"], lang),
            has_solution=has_solution,
            brevo_unsubscribe=BREVO_UNSUBSCRIBE,
        )
    )


def _kit_context(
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

        ctx = _kit_context(content, lang, brand, sector, out_dir, prev[1] if prev else None)
        email = render_email(env, ctx)
        problems += email_problems(email, lang, BREVO_UNSUBSCRIBE)
        (kit / f"email_{lang}.html").write_text(email, encoding="utf-8")
        (folder / "kit.md").write_text(kit_markdown(env, ctx, prev is not None), encoding="utf-8")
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
    return 0


if __name__ == "__main__":
    sys.exit(main())
