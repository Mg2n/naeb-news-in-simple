---
description: Phase 2 - bilingual writer (Arabic + English) and automatic checks
---
Repo: naeb-news-in-simple. Read CLAUDE.md first. If agent/sectors/ exists, follow the sector-pack layout: shared code and prompt templates stay sector-agnostic in agent/newsinsimple/ and agent/prompts/, sector-specific content (sources, style examples, brand, memes, puzzle theme) goes in agent/sectors/<SECTOR>/, data goes in data/<SECTOR>/, and every command takes SECTOR=... The news engine (agent/newsinsimple/fetch.py, rank.py) already picks 3 car stories per week into SQLite (data/pipeline.db). Now build the writer and checks. All AI is local through Ollama.

1. Write two style guides: agent/prompts/style_ar.md (in Arabic: friendly simple Modern Standard Arabic with a light Saudi touch, Arabic first then English model names in Latin letters, max 60 words per story, no exaggeration, light humor allowed, 10 good and 5 bad example sentences) and agent/prompts/style_en.md (same rules in plain English for Gulf readers).
2. agent/prompts/write_ar.txt and write_en.txt: given one article's text, return JSON {headline (max 8 words), body (max 60 words: what happened + why it matters to a driver or buyer in the Gulf), source_name}. Write the Arabic from the facts directly, not by translating the English.
3. agent/prompts/intro_meme.txt: one intro line per language and one meme caption per language (top_text, bottom_text) about this week's stories, choosing one of 5 template ids: traffic, showroom, fuel_station, desert_drive, parking.
4. agent/prompts/factcheck.txt: compare a written body with the article text and list any claim not supported.
5. agent/newsinsimple/checks.py: fail if any story date is older than 7 days, any link is not HTTP 200, any number in a body does not appear in the article text (handle Arabic-Indic digits), any body is over 60 words, the Arabic body contains English sentences (model names allowed), two stories cover the same event, or factcheck flags a claim. Separate warnings from failures clearly.
6. agent/newsinsimple/write.py: create the issue (slug = upcoming Sunday's date), write stories to the stories table, save data/output/<slug>/content.json and report.md. `make draft` runs fetch, rank, write and checks end to end and prints total time.
7. Tests for the number checker (including ١٢٣ digits), the Arabic word counter, and JSON parsing.

Test it and show me the result: run make draft, then show me content.json for both languages and report.md.
