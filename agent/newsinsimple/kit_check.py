"""make kit-check SLUG=...: the code-checked items of docs/generation-checklist.md, run on an
exported copy kit. Prints PASS / FAIL / WARN per item; exits 1 when any item fails.

The checks are run again from the draft (not read from content.json), so a kit made before a
rule changed is still caught. A failure the editor marked "reviewed, OK" counts as passed, with
the note. --offline skips the live link check (the items that need the network say so).
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from newsinsimple import backup, kit, photos, review
from newsinsimple.build_email import MAX_EMAIL_BYTES, email_problems, latest_slug
from newsinsimple.cards import LANGS
from newsinsimple.checks import Finding, LinkStatus, http_status, run_checks
from newsinsimple.config import load_settings
from newsinsimple.fetch import week_window
from newsinsimple.sector import Sector, SectorError, load_active
from newsinsimple.write import TOP_N, edition_extras, intro_meme_from_content

PASS, FAIL, WARN = "PASS", "FAIL", "WARN"
MAX_SUBJECT_CHARS = 70  # longer subject lines are cut off in most inboxes


@dataclass(frozen=True)
class Item:
    name: str
    result: str  # PASS, FAIL or WARN
    detail: str = ""

    def line(self) -> str:
        return f"{self.result:<4}  {self.name}" + (f": {self.detail}" if self.detail else "")


def _section(md: str, heading: str) -> str:
    """The first ```text block under '## <heading>' in kit.md ('' when missing)."""
    m = re.search(rf"^## {re.escape(heading)}\n(.*?)(?=^## |\Z)", md, flags=re.S | re.M)
    if not m:
        return ""
    block = re.search(r"```text\n(.*?)\n```", m.group(1), flags=re.S)
    return block.group(1).strip() if block else ""


def chosen_kind(out_dir: Path, story: dict[str, Any]) -> str:
    """ "photo", "logo" or "no photo": what the story's card is drawn on (photos.chosen)."""
    pick = photos.chosen(out_dir, story)
    if pick is None:
        return "no photo"
    return "logo" if pick[1].get("kind") == "logo" else "photo"


def expected_files(content: dict[str, Any], out_dir: Path, has_prev: bool) -> list[str]:
    """Every file the kit must hold, as kit.build_kit writes it."""
    names = ["email_ar.html", "email_en.html", "ar.zip", "en.zip",
             "next_week/mishwar_solution_ar.png", "next_week/mishwar_solution_en.png"]  # fmt: skip
    for lang in LANGS:
        for s in content[lang]["stories"]:
            n = int(s["position"])
            card = chosen_kind(out_dir, s)
            names.append(f"{lang}/card_{n}.{'jpg' if card == 'photo' else 'png'}")
        names += [f"{lang}/{f}" for f in ("kit.md", "meme.png", "logo.png", "mishwar.png")]
        if has_prev:
            names.append(f"{lang}/last_week_solution.png")
    return names


def code_findings(
    sector: Sector, content: dict[str, Any], status_of: Callable[[str], LinkStatus] | None
) -> list[Finding]:
    """The code checks, run again on the draft (the link check only when status_of is given)."""
    tz = ZoneInfo(load_settings().timezone)
    window = week_window(content["slug"], datetime.now(tz), tz)
    rep = run_checks(
        review.drafts(sector, content),
        now=window.end,
        status_of=status_of or (lambda url: LinkStatus(200, url)),
        extras=edition_extras(intro_meme_from_content(content)),
    )
    skipped = ("model check skipped", "skipped (no model)")
    return [
        f
        for f in rep.findings
        if f.check not in review.MODEL_CHECKS
        and not any(s in f.message for s in skipped)
        and (status_of is not None or f.check != "link")
    ]


def _check_item(
    name: str, checks: tuple[str, ...], found: list[Finding], content: dict[str, Any]
) -> Item:
    """PASS when none of these checks fails (or each failure was reviewed, OK)."""
    ok_keys = review.reviewed(content)
    fails, reviewed_notes = [], []
    for f in found:
        if f.check not in checks or f.level != "fail":
            continue
        row = {"check": f.check, "story": f.story, "lang": f.lang, "message": f.message}
        r = ok_keys.get(review.finding_key(row))
        if r:
            reviewed_notes.append(f"{f.line()} (reviewed, OK: {r['note']})")
        else:
            fails.append(f.line())
    warns = [f.line() for f in found if f.check in checks and f.level == "warn"]
    if fails:
        return Item(name, FAIL, "; ".join(fails))
    detail = "; ".join(reviewed_notes + [f"warning: {w}" for w in warns])
    return Item(name, PASS, detail)


def check_kit(
    sector: Sector,
    slug: str,
    status_of: Callable[[str], LinkStatus] | None = http_status,
    backups_root: Path | None = None,
) -> list[Item]:
    out_dir = sector.output_dir / slug
    content = review.load_content(out_dir)
    folder = kit.kit_dir(sector, slug)
    items: list[Item] = []
    add = items.append

    # The kit itself.
    if not folder.exists():
        return [Item("copy kit exported", FAIL, f"no {folder}: export it in the review app")]
    exported = content.get("kit_exported_at") or ""
    if content.get("kit_outdated") or review.status(content) == review.DRAFT:
        add(Item("kit is up to date", FAIL, "the draft changed after the export: export again"))
    else:
        add(Item("kit is up to date", PASS, f"exported {exported or '(by make kit)'}"))

    # Stories and their checks.
    n_ar, n_en = (len(content[lang]["stories"]) for lang in LANGS)
    add(Item(f"{TOP_N} stories", PASS if n_ar == n_en == TOP_N else FAIL, f"AR {n_ar}, EN {n_en}"))
    found = code_findings(sector, content, status_of)
    urls = [s["source_url"] for s in content["en"]["stories"]]
    one_link = all(urls) and urls == [s["source_url"] for s in content["ar"]["stories"]]
    if not one_link:
        add(Item("one source link per story", FAIL, "a story has no link or AR and EN differ"))
    elif status_of is None:
        add(Item("one source link per story, answering", WARN, "not tried (--offline)"))
    else:
        add(_check_item("one source link per story, answering", ("link", "source"), found, content))
    add(_check_item("every number is in the source article", ("numbers",), found, content))
    add(_check_item("headline and body lengths", ("length",), found, content))
    add(_check_item("numbers formatted the same in both languages", ("number-format",),
                    found, content))  # fmt: skip
    add(_check_item("money names its currency", ("currency",), found, content))
    open_now = review.open_failures(content)
    add(Item("no open failure (fixed, or reviewed, OK with a note)",
             FAIL if open_now else PASS,
             "; ".join(f"[{f['check']}] story {f['story']}: {f['message'][:80]}"
                       for f in open_now)))  # fmt: skip

    # Model checks.
    pending = review.model_pending(content)
    ran = set(content.get("checks", {}).get("checks_run") or [])
    warns = content.get("checks", {}).get("warnings") or []
    not_run = [w for w in warns if w.get("check") in review.MODEL_CHECKS
               and "could not run" in str(w.get("message"))]  # fmt: skip
    if pending:
        add(Item("model checks done", FAIL, f"still pending for {review.pending_label(pending)}"))
    elif not set(review.MODEL_CHECKS) <= ran or not_run:
        missing = [f"story {w.get('story')} {w.get('check')}" for w in not_run]
        add(Item("model checks done", FAIL, "did not run: " + (", ".join(missing) or "all")))
    else:
        add(Item("model checks done", PASS, "factcheck and Arabic-English comparison"))

    # Photos, meme, Mishwar.
    md = {lang: (folder / lang / "kit.md").read_text("utf-8") if (folder / lang / "kit.md")
          .exists() else "" for lang in LANGS}  # fmt: skip
    photo_problems, photo_notes = [], []
    for s in content["en"]["stories"]:
        n = int(s["position"])
        kind = chosen_kind(out_dir, s)
        photo_notes.append(f"{n}: {kind}")
        pick = photos.chosen(out_dir, s)
        if pick:
            for lang in LANGS:
                credit = pick[1].get(f"credit_{lang}", "")
                if not credit or credit not in md[lang]:
                    photo_problems.append(f"story {n} {lang}: credit missing from kit.md")
    add(Item("each story's photo chosen or no photo, with its credit",
             FAIL if photo_problems else PASS,
             "; ".join(photo_problems) or ", ".join(photo_notes)))  # fmt: skip
    meme_ok = all(content[lang].get("meme", {}).get("top_text") and
                  content[lang]["meme"].get("bottom_text") for lang in LANGS)  # fmt: skip
    meme_files = all((folder / lang / "meme.png").exists() for lang in LANGS)
    picked = "own captions" if content.get("meme_custom") else next(
        (f"option {i + 1}" for i, o in enumerate(content.get("meme_options") or [])
         if o.get("picked")), "the draft's")  # fmt: skip
    add(Item("meme picked", PASS if meme_ok and meme_files else FAIL,
             f"{picked}: {content['en'].get('meme', {}).get('top_text', '')!r}"))  # fmt: skip
    prev = kit.previous_issue(sector, slug)
    mishwar = all((folder / lang / "mishwar.png").exists() for lang in LANGS)
    solution = all((folder / lang / "last_week_solution.png").exists() for lang in LANGS)
    if not mishwar:
        add(Item("Mishwar and last week's solution", FAIL, "mishwar.png missing"))
    elif prev and not solution:
        add(Item("Mishwar and last week's solution", FAIL, f"no solution of {prev[0]}"))
    else:
        add(Item("Mishwar and last week's solution", PASS,
                 f"solution of {prev[0]}" if prev else "first issue: no solution yet"))  # fmt: skip

    # Files and emails.
    want = expected_files(content, out_dir, prev is not None)
    missing = [f for f in want if not (folder / f).exists()]
    add(Item("every kit file there", FAIL if missing else PASS,
             ", ".join(missing) or f"{len(want)} files"))  # fmt: skip
    problems, sizes = [], []
    for lang in LANGS:
        path = folder / f"email_{lang}.html"
        if not path.exists():
            problems.append(f"email_{lang}.html missing")
            continue
        html = path.read_text("utf-8")
        problems += email_problems(html, lang, kit.BREVO_UNSUBSCRIBE)
        sizes.append(f"{lang.upper()} {len(html.encode()) / 1024:.1f} KB")
    alt = [p for p in problems if "alt text" in p]
    big = [p for p in problems if "KB" in p]
    unsub = [p for p in problems if kit.BREVO_UNSUBSCRIBE in p]
    add(Item("alt text on every image", FAIL if alt else PASS, "; ".join(alt)))
    add(Item(f"each email under {MAX_EMAIL_BYTES // 1024} KB", FAIL if big else PASS,
             "; ".join(big) or ", ".join(sizes)))  # fmt: skip
    footer = [lang for lang in LANGS if kit.BREVO_UNSUBSCRIBE not in
              _footer(folder / f"email_{lang}.html")]  # fmt: skip
    add(Item(f"Brevo's {kit.BREVO_UNSUBSCRIBE} tag in each email's footer",
             FAIL if unsub or footer else PASS,
             "; ".join(unsub) or (f"not in the footer: {footer}" if footer else "")))  # fmt: skip
    for lang in LANGS:
        subject, preview = _section(md[lang], "Subject line"), _section(md[lang], "Preview text")
        if not subject or not preview:
            add(Item(f"subject line and preview text in {lang}/kit.md", FAIL,
                     "subject missing" if not subject else "preview text missing"))  # fmt: skip
        else:
            long = len(subject) > MAX_SUBJECT_CHARS
            add(Item(f"subject line and preview text in {lang}/kit.md", WARN if long else PASS,
                     f"subject {len(subject)} chars{' (long: may be cut off)' if long else ''}: "
                     f"{subject}"))  # fmt: skip

    # A backup since the export.
    found_b = backup.list_backups(sector.id, backups_root)
    since = date.fromisoformat(exported[:10]) if exported else date.min
    fresh = [b for b in found_b if b.day >= since and b.complete]
    add(Item("a backup made", PASS if fresh else FAIL,
             str(fresh[-1].path) if fresh else "run make backup"))  # fmt: skip
    return items


def _footer(path: Path) -> str:
    """The last part of an email (its footer), where the unsubscribe link must be."""
    if not path.exists():
        return ""
    html = path.read_text("utf-8")
    return html[int(len(html) * 0.6) :]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--slug", help="issue slug YYYY-MM-DD (default: the latest draft)")
    ap.add_argument("--sector", help="sector id (default: SECTOR from .env)")
    ap.add_argument("--offline", action="store_true", help="do not try the source links")
    args = ap.parse_args(argv)
    try:
        sector = load_active(args.sector)
    except SectorError as e:
        print(f"ERROR {e}", file=sys.stderr)
        return 2
    slug = args.slug or latest_slug(sector.output_dir)
    items = check_kit(sector, slug, None if args.offline else http_status)
    print(f"Generation checklist, code-checked items: {sector.id} {slug} "
          f"({kit.kit_dir(sector, slug)})\n")  # fmt: skip
    for it in items:
        print(it.line())
    fails = sum(it.result == FAIL for it in items)
    print(f"\n{len(items) - fails}/{len(items)} passed. The items for you are in "
          "docs/generation-checklist.md.")  # fmt: skip
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
