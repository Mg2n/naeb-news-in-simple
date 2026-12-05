---
description: Refactor the agent into one shared engine plus swappable sector packs (cars first)
---
Repo: naeb-news-in-simple. Read CLAUDE.md first. Phase 1 (news engine) is built for cars. Before Phase 2 adds more sector-specific content, refactor so the same engine can run any sector (cars now; later finance, AI and technology, and others) by adding a folder, not by changing code. Keep all current behavior and tests passing for cars.

1. Sector packs. Create agent/sectors/cars/ and move everything car-specific into it:
   - sources.yaml (from agent/sources.yaml)
   - sector.yaml with: id, name_ar, name_en, newsletter_name_ar, newsletter_name_en, audience (one line per language), countries_in_scope (default SA, AE, KW, QA, BH, OM), countries_out_of_scope_hint (e.g. Egypt, Jordan for Arabic queries), keep_keywords (ar + en), drop_keywords (ar + en), impact_definition (what "impact" means for this sector's readers), score_weights (gulf_relevance 2, impact 1, novelty 1, simplicity 1), max_non_gulf_picks (2), meme_templates (ids), puzzle_theme
   - prompts/ only for sector-specific overrides (e.g. extra scoring examples); shared prompt templates stay in agent/prompts/ and get placeholders like {sector_name_en}, {audience}, {impact_definition}, {countries_in_scope}
   - brand.yaml and memes/ will live here too (create empty placeholders)
   Also create agent/sectors/_template/ with the same files, blank and commented, for future sectors.
2. Engine. Remove every car word from agent/newsinsimple/ code and shared prompts. Add sector.py that loads and validates a pack (pydantic or a dataclass), with a clear error listing missing fields. The active sector comes from SECTOR in .env (default cars) or a SECTOR=... make variable / --sector flag on every command.
3. Topic filter. Before triage, drop candidates whose title and summary contain none of keep_keywords, and drop those matching drop_keywords. Update rank.txt and triage.txt so a story about a country outside countries_in_scope can score at most 2 on gulf_relevance, even if it is in Arabic. Re-check the Jordanian fuel price and Egyptian factory stories from this week now score low.
4. Data. Each sector uses data/<sector>/pipeline.db and data/<sector>/output/. Migrate the existing data/pipeline.db to data/cars/ without losing rows.
5. Tools. Add `make new-sector ID=<id>` (copies _template to agent/sectors/<id>/ and prints the next steps) and `make sector-check ID=<id>` (validates sector.yaml, tests every feed, and runs fetch to show how many candidates pass the keyword filter). Make `make doctor` show the active sector.
6. Docs. Update CLAUDE.md: add a "Sectors" section explaining engine vs sector packs, the folder layout, SECTOR, data/<sector>/, make new-sector and make sector-check, and the rule "no sector-specific words in agent/newsinsimple/". Update the Layout section paths.
7. Tests: sector loading and validation errors, keyword filter, out-of-scope country cap, and that two sectors' data never mix (use a tiny fake second sector in tests/fixtures).

Test it and show me the result: run make test, make sector-check ID=cars, then make fetch and make rank for cars and show that the top 3 is the same or better than before (and the Jordanian/Egyptian stories dropped), then run make new-sector ID=finance and show me the files it created.
