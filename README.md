# News In Simple / الأخبار ببساطة

A free weekly newsletter and website with the week's 3 most important car stories for Saudi Arabia and the Gulf, in plain Arabic and plain English. Built by NaebAI.

A local agent (Python + Ollama, no paid AI APIs) drafts each issue, a founder approves it, then it is published to the Astro site on Cloudflare and emailed through Brevo. See [CLAUDE.md](CLAUDE.md) for the rules and full design.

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
| `agent/` | Python agent: fetch, rank, write, check, cards, email, review app, publish, send |
| `agent/prompts/` | Shared AI prompt templates, as text files (sector words come from placeholders) |
| `agent/sectors/<id>/` | One sector pack: `sector.yaml`, `sources.yaml` (feeds), prompt notes, brand, memes. `cars` is the default; `make new-sector ID=<id>` adds one |
| `site/` | Astro website (Cloudflare Workers): `/ar` (default) and `/en` |
| `site/migrations/` | Cloudflare D1 SQL migrations (subscribers) |
| `data/` | Git-ignored: `<sector>/pipeline.db`, `<sector>/output/`, `backups/` |

## Commands

Run `make help` for the full list. `make fetch` and `make rank` work (add `WEEK=YYYY-MM-DD`, the issue Sunday, to rerun a past week, and `SECTOR=<id>` for a sector other than the default); `draft`, `build`, `review` and `send` come in later phases.
