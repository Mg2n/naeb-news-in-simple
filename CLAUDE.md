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
- No sector-specific words in agent/newsinsimple/ or agent/prompts/: they belong in agent/sectors/<id>/.

## Stack
- agent/: Python 3.12, uv, feedparser, trafilatura, httpx, Pillow, arabic-reshaper, python-bidi, Jinja2, FastAPI + HTMX (review app), SQLite at data/pipeline.db
- Local AI: Ollama, model from OLLAMA_MODEL (default qwen3:14b); headline triage uses TRIAGE_MODEL (qwen3:8b, faster; empty means OLLAMA_MODEL). Every call sends "think": false
- site/: Astro + TypeScript on Cloudflare Workers (static assets + API routes), Cloudflare D1 for subscribers and their per-sector subscriptions, self-hosted IBM Plex Sans Arabic (no Google Fonts), free *.workers.dev address until launch, Turnstile on signup, Cloudflare Web Analytics
- Email: Brevo API (free plan: 300 emails a day, enforced by DAILY_CAP)
- CI: GitHub Actions (ruff + pytest for agent, astro check + build for site, deploy on main)

## Layout
- agent/newsinsimple/ (the engine, same for every sector): sector.py, topic.py, sources.py, fetch.py, rank.py, fulltext.py, ollama.py, write.py, checks.py, brand.py, keynumber.py, cards.py, build_email.py, review_app.py, publish.py, send.py, db.py, config.py, doctor.py, sector_check.py
- agent/prompts/ (shared templates with {{placeholders}}): rank.txt, triage.txt, same_story.txt, country_check.txt, write_ar.txt, write_en.txt, headline_short.txt, proofread_ar.txt, crosslang.txt, intro_meme.txt, factcheck.txt, style_ar.md (shared rules), style_en.md
- agent/sectors/<id>/ (one sector pack): sector.yaml, sources.yaml, prompts/, brand.yaml, memes/, style_ar.md, style_en.md
- agent/sectors/_template/: blank, commented pack copied by make new-sector; agent/sectors/default.txt: default sector id
- agent/outlets.yaml: country of news outlets, and under domains: the display names (name_ar, name_en) of each outlet by web domain (shared by all sectors). Story source names come only from here; a missing domain fails the source check
- agent/scripts/: test_sources.py (make sources), migrate_to_sectors.py (one-off move of pre-sector data)
- agent/templates/: _email_base.html.j2 (shared layout; @font-face loads SITE_URL/fonts/*.woff2 ahead of the stack 'IBM Plex Sans Arabic', Tahoma, Arial), email_ar.html.j2, email_en.html.j2 (words only)
- agent/assets/fonts/: IBM Plex Sans Arabic (OFL), used for Arabic and English on cards and memes
- site/src/content/issues/<sector>/{ar,en}/<slug>.md and site/public/issues/<sector>/<slug>/: published issues; pages under /<lang>/<sector>/ (e.g. /ar/cars/issues/<slug>), /ar and /en list the sectors
- site/scripts/sectors.mjs: builds src/generated/sectors.json (git-ignored) from agent/sectors/*/sector.yaml and brand.yaml (skips _template) on every astro command; the site never hard-codes a sector or newsletter name
- site/src/pages/[lang]/: index (sector list + subscribe), subscribe, privacy, confirmed, unsubscribed; [sector]/index (latest issue + subscribe), [sector]/issues/ (archive, [slug]), [sector]/mishwar/[slug]. sitemap.xml.ts, robots.txt.ts
- site/src/pages/api/: subscribe (POST), confirm (GET), unsubscribe (GET one click, POST RFC 8058), subscribers (GET, Bearer SUBSCRIBERS_API_TOKEN, ?sector= required). Code in site/src/lib/server/ (db.ts, email.ts, turnstile.ts, validate.ts)
- site/src/lib/mishwar.ts: the puzzle generator and rules (seed "<sector>:<slug>", solution route first, then 6 checkpoints); tests in *.test.ts run with npm test (node --test)
- site/public/fonts/: IBM Plex Sans Arabic WOFF2 (Regular, SemiBold, Bold) + OFL.txt, served with a 1-year immutable cache and CORS * (site/public/_headers)
- site/migrations/: D1 SQL migrations. 0001: subscribers (id, email unique, created_at, signup_source) and subscriptions (id, subscriber_id, sector, lang ar/en/both, status pending/active/unsubscribed/bounced, confirm_token, unsub_token, created_at, confirmed_at, unsubscribed_at; unique (subscriber_id, sector)). One person, many sectors, each confirmed and unsubscribed on its own
- data/ (git-ignored): <sector>/pipeline.db, <sector>/output/<slug>/, backups/

## Sectors
One engine runs any sector (cars now; later finance, AI and technology, and others). A new sector is a new folder, not a code change.
- Engine: agent/newsinsimple/ and the shared prompts in agent/prompts/. Rule: no sector-specific words in agent/newsinsimple/ or agent/prompts/ (tests/test_sector.py checks this). Shared prompts get sector words through placeholders: {{sector_name_en}}, {{topic}}, {{audience}}, {{impact_definition}}, {{minor_definition}}, {{countries_in_scope}}, {{country_codes}}, {{topic_types}}, {{countries_out_of_scope_hint}}, {{newsletter_name_en}}, {{sector_notes}}.
- Sector pack: agent/sectors/<id>/
  - sector.yaml: id, names (ar/en), newsletter names, topic, audience (ar/en), countries_in_scope, primary_country, topic_types, countries_out_of_scope_hint, keep_keywords and drop_keywords (ar/en), impact_definition, minor_update_definition, score_weights, max_non_gulf_picks, meme_templates, puzzle_theme. sector.py validates it and lists every problem at once. _template/sector.yaml explains each field and the keyword rules.
  - sources.yaml: the sector's feeds.
  - prompts/: only overrides. <prompt>_notes.txt (e.g. rank_notes.txt) is inserted at {{sector_notes}}; a file named like a shared prompt (rank.txt) replaces it.
  - brand.yaml (colors, card pattern, puzzle teaser copy, topics: a card label and icon per topic_type; all optional), memes/<template>.png (1200x800, our own art; cars draws them with memes/draw.py, which refuses key objects in the caption bands), style_ar.md, style_en.md: the sector's look and tone.
- Active sector: SECTOR=<id> make variable or --sector flag on every command, else SECTOR in .env, else agent/sectors/default.txt (cars).
- Data: each sector uses data/<sector>/pipeline.db and data/<sector>/output/; sectors never share a database.
- Keyword filter: before triage, an item is dropped unless its title or summary matches a keep keyword; it is also dropped if its title matches a drop keyword.
- Country cap: rank asks the model for the story's country; a story about a country outside countries_in_scope gets gulf_relevance 2 at most, even in Arabic. agent/outlets.yaml tells the model where Google News outlets are from. Shortlisted stories are scored with their opening paragraphs (cached in articles.lead). After picking, each pick's country is checked against its full text (prompts/country_check.txt); an out-of-scope pick is re-scored with the cap and the next story takes its place (logged as SWAP).
- Variety and home country: scoring also returns a topic_type from sector.yaml topic_types; the top 3 has at most 1 story per topic_type (other excepted). A story in primary_country gets +1 gulf_relevance (max 5).
- Scores: articles.scores_json holds only the latest rank run's scores (cleared at the start of each run); score_cache keeps every score by prompt/model version for reuse, and triage_cache every triage answer (by triage model and prompt), so a rerun skips both.
- make new-sector ID=<id>: copy _template to agent/sectors/<id>/ and print next steps (or use /new-sector <id>).
- make sector-check ID=<id>: validate sector.yaml, test every feed, dry-run fetch to count candidates that pass the keyword filter (targets: 30+ working feeds, 50+ candidates a week).

## Commands
- make setup: install everything
- make doctor: show the active sector; check Python, Node, Ollama, model and env vars
- make test: all tests
- make fetch / make rank / make draft: run the pipeline (draft = fetch + rank + write + checks)
- make write: write both editions and run the checks from the week's existing picks (STORY=N rewrites only story N and keeps the others from the previous draft)
- Exit codes: make draft / make write exit 0 when a draft was produced, even with check failures (printed as "Draft ready: N failures to review"; the review app handles them). Non-zero only when a step crashes or there is nothing to draft (add WEEK=YYYY-MM-DD, the issue's Sunday, to rerun a past week; SECTOR=<id> for another sector)
- make new-sector ID=<id> / make sector-check ID=<id>: create and check a sector pack
- make sources: check every feed of the active sector (WRITE=1 marks feeds with 0 items active: false)
- make build: render cards (cards/<n>_<lang>.png), meme_<lang>.png, logo_<lang>.png and email_<lang>.html for the latest draft (SLUG=... for another); fails if an email is over 100 KB or an image has no alt. Empty SITE_URL builds with https://SITE_URL.invalid links (never send those)
- make preview: build, then open preview_<lang>.html (same emails with local image paths) in the browser
- make review: start the review app at http://127.0.0.1:8000
- make send SLUG=YYYY-MM-DD (add TEST=1 to send only to TEST_RECIPIENTS)
- make site-dev: migrate local D1, build, run the site + API with wrangler at http://127.0.0.1:8787 (site/.dev.vars; empty BREVO_API_KEY prints confirmation emails to the terminal instead of sending)
- make site-deploy: build, apply D1 migrations remotely, wrangler deploy. Until launch the site is on https://naeb-news-in-simple.<account>.workers.dev (no custom domain or routes); CI deploys on push to main once the SITE_URL repo variable is set
- make backup: export D1 subscribers and copy the sector's pipeline.db

## Conventions
- Issue slug = the Sunday send date, YYYY-MM-DD. Issue numbers count up from 1.
- Each story: headline max 8 words, body max 60 words, one source link.
- Writer: a reply that breaks a code-checkable rule or has a factcheck-flagged claim is rewritten (2 rewrites max); a headline still over 8 words gets prompts/headline_short.txt, then is a warning. Factcheck labels each claim new_fact or editor_explanation; only an unsupported new_fact fails. Then the Arabic gets a proofreading pass (grammar only; a change to numbers, Latin names or length is rejected), and crosslang.txt compares the two editions fact by fact (numbers, and/or, who, where, when): the version the article contradicts is rewritten once, and any mismatch left is a failure.
- Web addresses (Recalls.sa) are allowed in Arabic text and are not counted as English; when one edition names a website from the article and the other leaves it out, the other is rewritten once.
- Numbers: one format in both languages, Western digits with thousands commas (3,700) and a decimal point (3.16); years (1900-2099) stay as written. The writer formats numbers in code after the model; the number-format check fails anything else.
- Cards: no headline on the card (it is in the email under it). Each card shows the topic label from brand.yaml, the story's key number very large (keynumber.py: taken from the body, the same value in both languages, checked against the body before drawing) and the source small. A story with no shared number shows the label large with its icon.
- Memes: captions sit in the top 18% and bottom 22% of the image (cards.MEME_TOP_BAND, MEME_BOTTOM_BAND); scenes keep key objects between them.
- Money: an amount outside Saudi stories names its currency's country (ريال قطري, UAE dirhams); a bare riyal means Saudi riyals. Checked in code.
- Meme: the model writes 3 caption options and rates them; the funniest is picked, all are kept in content.json.
- Output: data/<sector>/output/<slug>/content.json (both editions + check results) and report.md
- Python: type hints, ruff formatting, small functions, pytest for every checker. Mock Ollama in tests.
- TypeScript: strict mode. Keep pages static; API routes only under /api.
- Prompts live in agent/prompts/ as text files, never hard-coded in Python.
- Emails: table layout, max 600px, under 100 KB, alt text on every image.
- Commit messages: short imperative ("Add rank step"). Approve commits as "Issue <n>: <slug>".

## Launch checklist (short)
Domain on Cloudflare with HTTPS; SPF, DKIM and DMARC set for the sending domain in Brevo; all secrets set (BREVO_API_KEY, TURNSTILE_SECRET, SUBSCRIBERS_API_TOKEN, CLOUDFLARE_API_TOKEN); review app bound to 127.0.0.1; unsubscribe works in one click; privacy page live; Web Analytics on; weekly make backup; mail-tester score 9/10 or better.
