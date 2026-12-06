---
description: Phase 6 - pilot issues, prompt tuning, backups and launch checklist
---
Repo: naeb-news-in-simple. Read CLAUDE.md first. If agent/sectors/ exists, follow the sector-pack layout: shared code and prompt templates stay sector-agnostic in agent/newsinsimple/ and agent/prompts/, sector-specific content (sources, style examples, brand, memes, puzzle theme) goes in agent/sectors/<SECTOR>/, data goes in data/<SECTOR>/, and every command takes SECTOR=... The full pipeline works: make draft, the review app with Approve, publish to the Cloudflare site, make send through Brevo. Now run the pilot and prepare launch.

1. Run make draft WEEK=... for the last 3 weeks (Google News after:/before: filters) to produce 3 pilot issues. For each, write data/pilot/<slug>-review.md scoring story choice, Arabic quality, English quality, accuracy and humor from 1 to 10, listing every error, and estimating the minutes of human editing needed.
2. Based on the reviews, improve agent/prompts/*.txt and the style guides. Re-run the worst pilot week and show the before and after.
3. Measure run time and memory per step. If a full draft takes more than 45 minutes on qwen3:14b, recommend qwen3:8b for ranking and 14b for writing, and implement per-step model settings.
4. Write docs/launch-checklist.md from the launch checklist in CLAUDE.md, checking every item you can verify automatically (SPF/DKIM/DMARC DNS records via dig, HTTPS, security headers (site/public/_headers), robots, sitemap, the font served from SITE_URL/fonts/ with long cache headers, unsubscribe headers present, emails under 100 KB, D1 backup export working) and marking the rest for a human.
5. Add `make backup` exporting D1 (database news-in-simple, tables subscribers and subscriptions: `npx wrangler d1 export news-in-simple --remote`) to data/backups/subscribers-<date>.sql and copying pipeline.db, keeping the last 8.

Test it and show me the result: show me the 3 pilot reviews, the prompt changes you made, timing per step, and the launch checklist with what passed.
