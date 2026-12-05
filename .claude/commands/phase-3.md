---
description: Phase 3 - photo cards, memes and Arabic/English email templates
---
Repo: naeb-news-in-simple. Read CLAUDE.md first. If agent/sectors/ exists, follow the sector-pack layout: shared code and prompt templates stay sector-agnostic in agent/newsinsimple/ and agent/prompts/, sector-specific content (sources, style examples, brand, memes, puzzle theme) goes in agent/sectors/<SECTOR>/, data goes in data/<SECTOR>/, and every command takes SECTOR=... The agent already writes data/output/<slug>/content.json with 3 stories in Arabic and English, an intro and meme captions. Now build the visuals and email templates.

Brand: name "News In Simple" / "نيوز إن سمبل"; colors in agent/brand.yaml (start with deep green #0F5C4C, sand #F4EBDD, charcoal #1E1E1E, accent orange #E8772E; we may change them later). Font: IBM Plex Sans Arabic (download the OFL font files into agent/assets/fonts/).

1. agent/newsinsimple/cards.py: for each story make a 1200x630 PNG per language: brand background with a simple road-line pattern, the headline large and bold, story number, the newsletter name in a corner, source name small. Arabic must use arabic-reshaper + python-bidi and be right-aligned; English left-aligned. Under 150 KB each. Save to data/output/<slug>/cards/.
2. Memes: create 5 original flat illustrations drawn with Pillow (no copyrighted images): traffic, showroom, fuel_station, desert_drive, parking. Put the caption top and bottom in the chosen language in an outlined bold font. Save meme_ar.png and meme_en.png.
3. agent/templates/email_ar.html.j2 (dir="rtl", lang="ar") and email_en.html.j2: table-based, 600px max, mobile friendly, dark-mode safe, font stack 'IBM Plex Sans Arabic', Tahoma, Arial. Layout: logo, intro, 3 stories (card image, headline, body, "المصدر" / "Source" link), meme, Mishwar puzzle teaser with a button to SITE_URL/<lang>/mishwar/<slug>, footer with {{unsubscribe_url}} and a link to the web version. Images use absolute URLs under SITE_URL/issues/<slug>/.
4. agent/newsinsimple/build_email.py and `make build`: render both emails into data/output/<slug>/email_ar.html and email_en.html; fail if either is over 100 KB or any image lacks alt text.
5. Add `make preview` that opens both HTML files in the browser.

Test it and show me the result: run make build for the latest draft and show me screenshots of both cards for story 1, both memes, and both emails.
