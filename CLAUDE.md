# News In Simple

A free weekly newsletter that explains the week's 3 most important car stories for Saudi Arabia and the Gulf, in plain Arabic and plain English. Built by NaebAI.

## How it works
1. Thursday 21:00 (Asia/Riyadh) the local agent fetches car news from RSS feeds, ranks it, and picks the top 3 stories of the last 7 days.
2. It writes an Arabic edition and an English edition (each written from the facts, not translated), makes photo cards and a meme, and runs checks. Then it finds up to 3 licensed photos per story for the card backgrounds.
3. A founder reviews both editions in the review app (localhost:8000): edits, picks the meme and each story's photo (or no photo), marks check failures "reviewed, OK".
4. "Export copy kit" (or make kit) writes data/<sector>/kits/<slug>/: per language the cards, meme, Mishwar image and kit.md (every text block in order), a browser preview of each email, and a zip per language.
5. The founder pastes the kit into Brevo by hand and sends from Brevo. There is no website and no automatic sending for now.
6. Each issue carries Mishwar, a weekly route puzzle, as an image; the next week's kit carries its solution.

## Hard rules
- All AI runs locally through Ollama. Never add a paid AI API.
- Nothing is sent to subscribers without a human review. The agent never sends email or publishes anything; the founder sends from Brevo.
- Only confirmed (double opt-in) subscribers receive issues (a Brevo double opt-in form and list). Every email has Brevo's one-click unsubscribe link ({{ unsubscribe }}).
- Never invent facts. Every number in a story must appear in its source article. Every story links to its source.
- Only photos with a reuse licence or from official press sites, always credited. Wikimedia Commons files under CC0, public domain, CC BY or CC BY-SA; or a brand's official press site (editorial use, "Photo: <brand>"). Never the news article's own photo (nothing from the story's website). Memes use only our own templates.
- Arabic is the default language. Arabic pages and emails use dir="rtl" lang="ar".
- Never commit secrets. Settings come from .env.
- No sector-specific words in agent/newsinsimple/ or agent/prompts/: they belong in agent/sectors/<id>/.

## Stack
- agent/: Python 3.12, uv, feedparser, trafilatura, httpx, Pillow, arabic-reshaper, python-bidi, Jinja2, FastAPI + HTMX (review app), SQLite at data/pipeline.db
- Local AI: Ollama, model from OLLAMA_MODEL (default qwen3:14b); headline triage uses TRIAGE_MODEL (qwen3:8b, faster; empty means OLLAMA_MODEL). Every call sends "think": false
- Email: Brevo, by hand (paste the copy kit into a campaign; free plan: 300 emails a day)
- site/ (PARKED: kept in the repo, tested in CI, not deployed): Astro + TypeScript on Cloudflare Workers, D1 subscribers and per-sector subscriptions, self-hosted IBM Plex Sans Arabic, Turnstile, Web Analytics
- CI: GitHub Actions (ruff + pytest for agent; npm test, astro check + build for the parked site). No deploy job

## Layout
- agent/newsinsimple/ (the engine, same for every sector): sector.py, topic.py, sources.py, fetch.py, rank.py, fulltext.py, ollama.py, write.py, checks.py, brand.py, keynumber.py, cards.py, build_email.py, review.py (what the review app does: edits, re-checks, reviewed-OK, meme and photo picks, export, sent), review_app.py (FastAPI + HTMX web part, 127.0.0.1 only), db.py, config.py, doctor.py, sector_check.py, mishwar.py (puzzle grid and images), kit.py (make kit), photos.py (story photos)
- agent/prompts/ (shared templates with {{placeholders}}): rank.txt, triage.txt, same_story.txt, country_check.txt, write_ar.txt, write_en.txt, headline_short.txt, proofread_ar.txt, crosslang.txt, intro_meme.txt, factcheck.txt, photo_subject.txt, photo_relevance.txt, logo_relevance.txt, style_ar.md (shared rules), style_en.md
- agent/sectors/<id>/ (one sector pack): sector.yaml, sources.yaml, prompts/, brand.yaml, memes/, puzzle/start.png (optional Mishwar start marker; cars draws a car with puzzle/draw.py), press_sites.yaml (brands' official press sites for photos; optional), style_ar.md, style_en.md
- agent/sectors/_template/: blank, commented pack copied by make new-sector; agent/sectors/default.txt: default sector id
- agent/outlets.yaml: country of news outlets, and under domains: the display names (name_ar, name_en) of each outlet by web domain (shared by all sectors). Story source names come only from here; a missing domain fails the source check
- agent/scripts/: test_sources.py (make sources), migrate_to_sectors.py (one-off move of pre-sector data), install_schedule.py (make schedule: launchd on macOS, Task Scheduler on Windows; Thursday 21:00 TIMEZONE converted to local time at install), run_draft.py (what the job runs: make draft, log to data/logs/, desktop notification)
- agent/templates/review/ (review app pages) and agent/assets/review/ (review.css, htmx.min.js 2.x vendored with its 0BSD licence; no CDN)
- agent/templates/: _email_base.html.j2 (shared layout; with a SITE_URL, @font-face loads SITE_URL/fonts/*.woff2 ahead of the stack 'IBM Plex Sans Arabic', Tahoma, Arial; the kit has no SITE_URL, so no web font, no web links, and the puzzle is an image), email_ar.html.j2, email_en.html.j2 (words only, also used for the kit's labels and footer line), kit.md.j2 (one language of the copy kit)
- agent/assets/fonts/: IBM Plex Sans Arabic (OFL), used for Arabic and English on cards and memes
- data/ (git-ignored): <sector>/pipeline.db, <sector>/output/<slug>/, <sector>/kits/<slug>/, backups/
- site/ (PARKED, not deployed; do not build on it unless asked):
  - site/src/content/issues/<sector>/{ar,en}/<slug>.md and site/public/issues/<sector>/<slug>/: published issues; pages under /<lang>/<sector>/ (e.g. /ar/cars/issues/<slug>), /ar and /en list the sectors
  - site/scripts/sectors.mjs: builds src/generated/sectors.json (git-ignored) from agent/sectors/*/sector.yaml and brand.yaml (skips _template) on every astro command; the site never hard-codes a sector or newsletter name
  - site/src/pages/[lang]/: index (sector list + subscribe), subscribe, privacy, confirmed, unsubscribed; [sector]/index (latest issue + subscribe), [sector]/issues/ (archive, [slug]), [sector]/mishwar/[slug]. sitemap.xml.ts, robots.txt.ts
  - site/src/pages/api/: subscribe (POST), confirm (GET), unsubscribe (GET one click, POST RFC 8058), subscribers (GET, Bearer SUBSCRIBERS_API_TOKEN, ?sector= required). Code in site/src/lib/server/ (db.ts, email.ts, turnstile.ts, validate.ts)
  - site/src/lib/mishwar.ts: the puzzle generator and rules (seed "<sector>:<slug>", solution route first, then 6 checkpoints); tests in *.test.ts run with npm test (node --test)
  - site/public/fonts/: IBM Plex Sans Arabic WOFF2 (Regular, SemiBold, Bold) + OFL.txt, served with a 1-year immutable cache and CORS * (site/public/_headers)
  - site/migrations/: D1 SQL migrations. 0001: subscribers (id, email unique, created_at, signup_source) and subscriptions (id, subscriber_id, sector, lang ar/en/both, status pending/active/unsubscribed/bounced, confirm_token, unsub_token, created_at, confirmed_at, unsubscribed_at; unique (subscriber_id, sector)). One person, many sectors, each confirmed and unsubscribed on its own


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
- make fetch / make rank / make draft: run the pipeline (draft = fetch + rank + write + checks + photos; a failed photo step only leaves the cards plain)
- make photos (SLUG=..., STORY=N): the model names each story's subject in English, the brand behind it (company) and the story's country (prompts/photo_subject.txt); search Wikimedia Commons (CC0, public domain, CC BY, CC BY-SA; at least 1200px wide, landscape; the title or one category must name every word of the subject; then the model reads each file's title, description and categories and answers whether it shows the subject, prompts/photo_relevance.txt, at most 10 checks; the no's are dropped; when the subject is a brand or a model and the story names years, photos whose title (else categories) shows one of those years or a later one rank first, photos with no year next, and older ones last, kept and marked older_generation), then, when Commons gave fewer than 3, the brand's press site from press_sites.yaml (the og:image of its release pages, full size). Never anything from the story's own site. When the subject is a brand or a model (company set), the brand's logo is one extra candidate (<n>_logo.png, kind "logo"): a Commons SVG titled with the brand and "logo" in a logos category, public domain (PD textlogo; a trademark note is the only restriction allowed for logos), CC0, CC BY or CC BY-SA, rendered to PNG by Commons and checked by the model (prompts/logo_relevance.txt: the brand's own logo, not a sister company's). Saves up to 3 photo candidates plus the logo to output/<slug>/photos/ (<n>_<i>.jpg, <n>_logo.png and photos.json: subject, brand, company, country, model_years, story_url, candidates with kind, file, title, older_generation, source URL, author, licence and credit_ar/credit_en, chosen: index or null for no photo; the first is chosen by default). make photos-check: which press sites a script can read
- make write: write both editions and run the checks from the week's existing picks (STORY=N rewrites only story N and keeps the others from the previous draft)
- Exit codes: make draft / make write exit 0 when a draft was produced, even with check failures (printed as "Draft ready: N failures to review"; the review app handles them). Non-zero only when a step crashes or there is nothing to draft (add WEEK=YYYY-MM-DD, the issue's Sunday, to rerun a past week; SECTOR=<id> for another sector)
- make new-sector ID=<id> / make sector-check ID=<id>: create and check a sector pack
- make sources: check every feed of the active sector (WRITE=1 marks feeds with 0 items active: false)
- make build: render cards (cards/<n>_<lang>.png, or .jpg when drawn on the chosen photo), meme_<lang>.png, logo_<lang>.png and email_<lang>.html for the latest draft (SLUG=... for another); fails if an email is over 100 KB or an image has no alt. Empty SITE_URL builds with https://SITE_URL.invalid links (never send those)
- make preview: build, then open preview_<lang>.html (same emails with local image paths) in the browser
- make kit (SLUG=YYYY-MM-DD, default the latest draft): rebuild the images and write the copy kit to data/<sector>/kits/<slug>/: ar/ and en/ (card_1..3 .png or .jpg, meme.png, logo.png, mishwar.png, last_week_solution.png when there was a draft the week before, kit.md: subject, preview text, intro, stories (with the photo credit under a photo card), meme caption, puzzle text, footer line, each in its own block), email_ar.html and email_en.html (preview with images from the folders), ar.zip, en.zip, and next_week/ (this puzzle solved). Rebuilt from scratch each run; fails if an email is over 100 KB or an image has no alt
- make review: start the review app at http://127.0.0.1:8000 (127.0.0.1 only). Issue list with status (draft, kit exported, sent); per issue: the checks (failures red, each can be marked "reviewed, OK" with a required note), both emails side by side exactly as the kit's email_<lang>.html, inline edits of the intro and each story (saving re-runs the code checks for the whole issue and the model checks, factcheck + Arabic-English comparison, only for the edited stories, keeps the link check and the other stories' model results, rebuilds the cards, mirrors the texts in pipeline.db), Regenerate story N (make write STORY=N; keeps the review state), the meme picker (the 3 saved options or your own captions), the photo picker (candidates from photos.json with Logo card and Older generation badges, or No photo; Find photos again with an optional subject), Export copy kit (blocked while a failure is open; runs kit.build_kit), Show in Finder, Mark as sent in Brevo. Every change is logged under "## Review log" at the end of report.md. A change after an export sets the issue back to draft (export again); a sent issue cannot be changed. Model steps run in the background, one per issue
- make schedule (DRY=1 to preview) / make unschedule: the Thursday 21:00 make draft job with a desktop notification
- make site-dev (parked): run the website + API locally with wrangler at http://127.0.0.1:8787. make site-deploy refuses while the site is parked
- make backup: copy the sector's pipeline.db to data/backups/

## Conventions
- Issue slug = the Sunday send date, YYYY-MM-DD. Issue numbers count up from 1.
- Each story: headline max 8 words, body max 60 words, one source link.
- Writer: a reply that breaks a code-checkable rule or has a factcheck-flagged claim is rewritten (2 rewrites max); a headline still over 8 words gets prompts/headline_short.txt, then is a warning. Factcheck labels each claim new_fact or editor_explanation; only an unsupported new_fact fails. Then the Arabic gets a proofreading pass (grammar only; a change to numbers, Latin names or length is rejected), and crosslang.txt compares the two editions fact by fact (numbers, and/or, who, where, when): the version the article contradicts is rewritten once, and any mismatch left is a failure.
- Web addresses (Recalls.sa) are allowed in Arabic text and are not counted as English; when one edition names a website from the article and the other leaves it out, the other is rewritten once.
- Numbers: one format in both languages, Western digits with thousands commas (3,700) and a decimal point (3.16); years (1900-2099) stay as written. The writer formats numbers in code after the model; the number-format check fails anything else.
- Cards: no headline on the card (it is in the email under it). Each card shows the topic label from brand.yaml, the story's key number very large (keynumber.py: taken from the body, the same value in both languages, checked against the body before drawing) and the source small. A story with no shared number shows the label large with its icon. With a chosen photo (photos.chosen; ignored if the story's source URL changed) the card is a JPEG: the photo cover-cropped as background under a brand-primary gradient (light at the top, dark at the foot), the same label and number on top, the source and the photo credit small at the bottom. With a chosen logo the card is a PNG: the brand-green card with its pattern, the logo large on a light panel on the end side (left in Arabic, right in English), the topic label and key number beside it, the source and "Logo: ..." credit small at the foot. The email also prints the credit under the card. Commons CC BY-SA photos make the card a derivative work: the card is CC BY-SA too.
- Memes: captions sit in the top 18% and bottom 22% of the image (cards.MEME_TOP_BAND, MEME_BOTTOM_BAND); scenes keep key objects between them.
- Money: an amount outside Saudi stories names its currency's country (ريال قطري, UAE dirhams); a bare riyal means Saudi riyals. Checked in code.
- Meme: the model writes 3 caption options and rates them; the funniest is picked, all are kept in content.json.
- Output: data/<sector>/output/<slug>/content.json (both editions + check results; review fields: status draft/kit_exported/sent, reviewed [key, check, story, lang, message, note, at], kit_exported_at, kit_outdated, sent_at, checked_at, meme_custom) and report.md (ends with the review log); review/ holds the puzzle images drawn for the app's preview
- Python: type hints, ruff formatting, small functions, pytest for every checker. Mock Ollama in tests.
- TypeScript (parked site): strict mode. Keep pages static; API routes only under /api.
- Prompts live in agent/prompts/ as text files, never hard-coded in Python.
- Emails: table layout, max 600px, under 100 KB, alt text on every image.
- Mishwar: 6x6 grid seeded by "<sector>:<slug>" (mishwar.py; same grid as the parked site's src/lib/mishwar.ts, checked by a test). The solution route is built first, then the start, the flag and 6 numbered checkpoints are placed on it. The kit shows the unsolved grid; the next week's kit shows it solved.
- Commit messages: short imperative ("Add rank step").

## Launch checklist (short)
Sending domain verified in Brevo with SPF, DKIM and DMARC; a Brevo double opt-in signup form and list per sector and language; the Brevo template footer has the unsubscribe link and the sender's address; a privacy note on the signup form; review app bound to 127.0.0.1; weekly make backup; mail-tester score 9/10 or better.
