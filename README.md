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
| `site/` | Astro website + subscriber API (Cloudflare Workers): `/ar` (default) and `/en`, each sector under `/<lang>/<sector>/` |
| `site/migrations/` | Cloudflare D1 SQL migrations (subscribers and per-sector subscriptions) |
| `data/` | Git-ignored: `<sector>/pipeline.db`, `<sector>/output/`, `backups/` |

## Commands

Run `make help` for the full list. `make fetch` and `make rank` work (add `WEEK=YYYY-MM-DD`, the issue Sunday, to rerun a past week, and `SECTOR=<id>` for a sector other than the default); `draft`, `build`, `review` and `send` come in later phases.

## The website

The site lists every sector pack in `agent/sectors/` (generated at build time), shows each sector's issues and its weekly Mishwar puzzle, and runs the subscriber API on the same Worker.

```sh
make site-dev   # http://127.0.0.1:8787 with a local D1; confirmation emails print in the terminal
```

Local secrets live in `site/.dev.vars` (copied from `site/.dev.vars.example`): with an empty `BREVO_API_KEY` nothing is sent, and the Turnstile test secret accepts any token.

### Deploy the site (free workers.dev address until launch)

Until launch the site is served at **`https://naeb-news-in-simple.<account>.workers.dev`**, where `<account>` is your workers.dev subdomain. No custom domain or routes are configured yet. Once the first deploy prints the real address, put it in `.env` as `SITE_URL` (and in this paragraph).

One-time setup:

```sh
cd site
npx wrangler login
npx wrangler d1 create news-in-simple          # paste the database_id into wrangler.jsonc
npx wrangler secret put BREVO_API_KEY
npx wrangler secret put TURNSTILE_SECRET       # from a Turnstile widget for the workers.dev host
npx wrangler secret put SUBSCRIBERS_API_TOKEN  # the same value as in .env
# set SENDER_EMAIL in wrangler.jsonc "vars" (a sender verified in Brevo)
SITE_URL=https://naeb-news-in-simple.<account>.workers.dev \
PUBLIC_TURNSTILE_SITE_KEY=<site key> PUBLIC_CF_ANALYTICS_TOKEN=<token> npm run deploy
```

After that, GitHub Actions deploys on every push to `main` once tests pass. In the repo settings add secrets `CLOUDFLARE_API_TOKEN` (Workers + D1 edit) and `CLOUDFLARE_ACCOUNT_ID`, and variables `SITE_URL`, `PUBLIC_TURNSTILE_SITE_KEY` and `PUBLIC_CF_ANALYTICS_TOKEN`. The deploy job stays off until `SITE_URL` is set.

