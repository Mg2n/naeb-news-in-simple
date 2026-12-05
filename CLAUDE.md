# News In Simple

A free weekly newsletter and website that explains the week's 3 most important car stories for Saudi Arabia and the Gulf, in plain Arabic and plain English. Built by NaebAI.

## How it works
1. Thursday 21:00 (Asia/Riyadh) the local agent fetches car news from RSS feeds, ranks it, and picks the top 3 stories of the last 7 days.
2. It writes an Arabic edition and an English edition (each written from the facts, not translated), makes photo cards and a meme, and runs checks.
3. A founder reviews both editions in the review app (localhost:8000) and clicks Approve.
4. Approve publishes the issue to the website (git push, auto deploy) and the sender emails confirmed subscribers through Brevo.
5. Each issue links to Mishwar, a weekly route puzzle on the website.

## Hard rules
- All AI runs locally through Ollama. Never add a paid AI API.
- Nothing is sent to subscribers without a human Approve.
- Only confirmed (double opt-in) subscribers receive issues. Every email has a one-click unsubscribe link and List-Unsubscribe headers.
- Never invent facts. Every number in a story must appear in its source article. Every story links to its source.
- Never copy photos from news articles. Use only our generated cards and our own meme templates.
- Arabic is the default language. Arabic pages and emails use dir="rtl" lang="ar".
- Never commit secrets. Settings come from .env (agent) and wrangler secrets (site).

## Stack
- agent/: Python 3.12, uv, feedparser, trafilatura, httpx, Pillow, arabic-reshaper, python-bidi, Jinja2, FastAPI + HTMX (review app), SQLite at data/pipeline.db
- Local AI: Ollama, model from OLLAMA_MODEL (default qwen3:14b, fallback qwen3:8b)
- site/: Astro + TypeScript on Cloudflare Workers (static assets + API routes), Cloudflare D1 for subscribers, Turnstile on signup, Cloudflare Web Analytics
- Email: Brevo API (free plan: 300 emails a day, enforced by DAILY_CAP)
- CI: GitHub Actions (ruff + pytest for agent, astro check + build for site, deploy on main)

## Layout
- agent/newsinsimple/: sources.py, fetch.py, rank.py, fulltext.py, ollama.py, write.py, checks.py, cards.py, build_email.py, review_app.py, publish.py, send.py, db.py, config.py
- agent/prompts/: rank.txt, triage.txt, same_story.txt, write_ar.txt, write_en.txt, intro_meme.txt, factcheck.txt, style_ar.md, style_en.md
- agent/sources.yaml: news feeds (name, url, lang, region, weight)
- agent/templates/: email_ar.html.j2, email_en.html.j2
- agent/assets/: fonts, meme templates; agent/brand.yaml: colors
- site/src/content/issues/{ar,en}/<slug>.md and site/public/issues/<slug>/: published issues
- site/migrations/: D1 SQL migrations
- data/ (git-ignored): pipeline.db, output/<slug>/, backups/

## Commands
- make setup: install everything
- make doctor: check Python, Node, Ollama, model and env vars
- make test: all tests
- make fetch / make rank / make draft: run the pipeline (add WEEK=YYYY-MM-DD, the issue's Sunday, to rerun a past week)
- make sources: check every feed (WRITE=1 marks feeds with 0 items active: false)
- make build: render cards and both emails for the latest draft
- make review: start the review app at http://127.0.0.1:8000
- make send SLUG=YYYY-MM-DD (add TEST=1 to send only to TEST_RECIPIENTS)
- make site-dev / make site-deploy
- make backup: export D1 subscribers and copy pipeline.db

## Conventions
- Issue slug = the Sunday send date, YYYY-MM-DD. Issue numbers count up from 1.
- Each story: headline max 8 words, body max 60 words, one source link.
- Python: type hints, ruff formatting, small functions, pytest for every checker. Mock Ollama in tests.
- TypeScript: strict mode. Keep pages static; API routes only under /api.
- Prompts live in agent/prompts/ as text files, never hard-coded in Python.
- Emails: table layout, max 600px, under 100 KB, alt text on every image.
- Commit messages: short imperative ("Add rank step"). Approve commits as "Issue <n>: <slug>".

## Launch checklist (short)
Domain on Cloudflare with HTTPS; SPF, DKIM and DMARC set for the sending domain in Brevo; all secrets set (BREVO_API_KEY, TURNSTILE_SECRET, SUBSCRIBERS_API_TOKEN, CLOUDFLARE_API_TOKEN); review app bound to 127.0.0.1; unsubscribe works in one click; privacy page live; Web Analytics on; weekly make backup; mail-tester score 9/10 or better.
