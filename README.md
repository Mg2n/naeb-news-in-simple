# News In Simple / الأخبار ببساطة

A free weekly newsletter and website with the week's 3 most important car stories for Saudi Arabia and the Gulf, in plain Arabic and plain English. Built by NaebAI.

A local agent (Python + Ollama, no paid AI APIs) drafts each issue and a founder reviews it. `make kit` then writes a copy kit (text blocks, images, an email preview and a zip per language) that the founder pastes into Brevo by hand. There is no website and no automatic sending for now. See [CLAUDE.md](CLAUDE.md) for the rules and full design.

## Requirements

- Python 3.12 and [uv](https://docs.astral.sh/uv/)
- Node 22.23 or newer (Node 24 recommended)
- [Ollama](https://ollama.com) with the model pulled: `ollama pull qwen3:14b`
- `sqlite3` (for `make backup`)

## Get started

```sh
make setup     # install dependencies, create data/ and .env
# fill in .env
make doctor    # every line should say OK
make test
```

## Layout

| Path | What it is |
|---|---|
| `agent/` | Python agent: fetch, rank, write, check, photos, cards, email, copy kit, review app |
| `agent/prompts/` | Shared AI prompt templates, as text files (sector words come from placeholders) |
| `agent/sectors/<id>/` | One sector pack: `sector.yaml`, `sources.yaml` (feeds), prompt notes, brand, memes. `cars` is the default; `make new-sector ID=<id>` adds one |
| `site/` | **Parked**: Astro website + subscriber API (Cloudflare Workers, D1). Kept and tested, not deployed |
| `data/` | Git-ignored: `<sector>/pipeline.db`, `<sector>/output/`, `<sector>/kits/`, `backups/` |

## Commands

Run `make help` for the full list. Add `WEEK=YYYY-MM-DD` (the issue Sunday) to rerun a past week and `SECTOR=<id>` for a sector other than the default.

```sh
make draft                 # fetch, rank, write both editions, run the checks
make photos                # licensed story photos (Commons, then press sites); part of make draft
make kit                   # copy kit for the latest draft (SLUG=YYYY-MM-DD for another)
```

The kit lands in `data/<sector>/kits/<slug>/`:

| Path | What it is |
|---|---|
| `ar/`, `en/` | `card_1..3` (`.jpg` when drawn on a story photo, else `.png`), `meme.png`, `logo.png`, `mishwar.png`, `last_week_solution.png` (from the second issue on) and `kit.md`: subject, preview text, intro, each story, meme caption, puzzle text and footer line, one block each, in the order they go into Brevo |
| `email_ar.html`, `email_en.html` | Open in a browser to see how the email should look |
| `ar.zip`, `en.zip` | Each language folder, zipped |
| `next_week/` | This week's Mishwar solved, for reference (next week's kit includes it) |

Review each draft in the browser with `make review` (http://127.0.0.1:8000): fix texts, pick the meme and the photos, mark failures "reviewed, OK", then **Export copy kit** and, once you have sent it from Brevo, **Mark as sent in Brevo**. `make schedule` runs `make draft` every Thursday at 21:00 Riyadh time with a desktop notification (`make schedule DRY=1` shows the job first; `make unschedule` removes it).

## The website (parked)

`site/` holds a finished Astro website with subscriber API, D1 database and an interactive Mishwar. It is **parked**: kept in the repo and type-checked and built in CI so it does not rot, but not deployed, and CI has no deploy job. `make site-deploy` refuses. To try it locally: `make site-dev` (http://127.0.0.1:8787, local D1, confirmation emails printed in the terminal). If it comes back, its deploy steps are in the git history of this README (commit "Phase 4: website, signup, Mishwar").
