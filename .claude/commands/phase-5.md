---
description: Phase 5 - review app with Approve, publish to the site, send through Brevo
---
Repo: naeb-news-in-simple. Read CLAUDE.md first. The agent drafts issues into data/pipeline.db and data/output/<slug>/ (content.json, cards, memes, email_ar.html, email_en.html, report.md). The website in site/ reads issues from site/src/content/issues/{ar,en}/<slug>.md and images from site/public/issues/<slug>/. Subscribers are served by GET SUBSCRIBERS_API_URL/api/subscribers with a Bearer token. Build review, publish and send.

1. agent/newsinsimple/review_app.py (FastAPI + Jinja + HTMX) on 127.0.0.1:8000 only: list of issues with status; issue page with the Arabic and English editions side by side (rendered email previews), report.md checks at the top (failures in red block approval), inline edit of each headline and body (re-run checks and rebuild cards after saving), a "Regenerate story N" button, and an Approve button.
2. agent/newsinsimple/publish.py, called by Approve: write both Markdown files and copy images into site/, git add/commit ("Issue <n>: <slug>")/push on main, set status published, then poll SITE_URL until the issue page returns 200.
3. agent/newsinsimple/send.py and `make send SLUG=...`: fetch active subscribers fresh, build per-language recipient lists (both = gets both), send through the Brevo transactional API with List-Unsubscribe and List-Unsubscribe-Post headers and a per-subscriber {{unsubscribe_url}}, max DAILY_CAP per day, record every send in the sends table, skip anyone already sent for this issue, and resume safely after a crash. TEST=1 sends only to TEST_RECIPIENTS from .env. Print a summary.
4. Schedule: agent/scripts/install_schedule.py installs a launchd job (macOS) or Task Scheduler task (Windows) to run `make draft` on Thursdays at 21:00 Asia/Riyadh, with a desktop notification when it finishes or fails. Sending stays manual after Approve, or the Approve page can schedule it for Sunday 08:00.
5. Tests for send dedupe, the daily cap, and resume.

Test it and show me the result: approve the latest draft against a local site build, do a TEST=1 send to TEST_RECIPIENTS, interrupt a send halfway and resume it, and show me the sends table.
