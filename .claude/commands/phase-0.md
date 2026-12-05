---
description: Phase 0 - set up the repo skeleton, tooling and make doctor
---
You are setting up the repo for "News In Simple" (repo: naeb-news-in-simple), a free weekly car-news newsletter for Saudi Arabia and the Gulf with separate Arabic (default, RTL) and English editions. A local AI agent (Python + Ollama qwen3:14b, no paid AI APIs) drafts each issue; a founder approves it; it is published to an Astro website on Cloudflare and emailed through the Brevo API. Subscribers live in Cloudflare D1. Read CLAUDE.md first and keep it as is.

Create this structure:
- agent/ : Python 3.12 project managed with uv (pyproject.toml), package agent/newsinsimple/ with empty modules fetch.py, rank.py, write.py, checks.py, cards.py, build_email.py, review_app.py, publish.py, send.py, db.py, config.py; agent/tests/; agent/prompts/; agent/sources.yaml (empty list for now)
- site/ : Astro project (TypeScript) with the Cloudflare adapter, routes /ar (default) and /en, placeholder home pages
- site/migrations/ for D1
- data/ (git-ignored) for pipeline.db and output/
- .env.example, .gitignore, Makefile, README.md
- .github/workflows/ci.yml running ruff + pytest for agent/ and astro check + build for site/

config.py loads settings from .env: OLLAMA_URL, OLLAMA_MODEL (default qwen3:14b), BREVO_API_KEY, SENDER_EMAIL, SITE_URL, SUBSCRIBERS_API_URL, SUBSCRIBERS_API_TOKEN, DAILY_CAP=300, TEST_RECIPIENTS, TIMEZONE=Asia/Riyadh.
db.py creates SQLite tables at data/pipeline.db: sources, articles, runs, issues, stories, sends (articles has url unique, title, summary, text, published_at, lang, text_hash, status, scores_json; issues has number, slug, status draft/approved/published/sent, intro_ar, intro_en, meme_ar, meme_en, puzzle_seed, timestamps; stories has issue_id, position 1-3, article_id, headline_ar, body_ar, headline_en, body_en, card_ar_path, card_en_path, source_name, source_url; sends has issue_id, subscriber_id, lang, brevo_message_id, status, sent_at).

Makefile targets: setup, doctor, test, fetch, rank, draft, build, review, send, backup, site-dev, site-deploy (the later ones can be stubs). `make doctor` must check Python, uv, Node, Ollama running, the model pulled (and time a 100-word answer), and required env vars, printing OK/FAIL per line.

Test it and show me the result.
