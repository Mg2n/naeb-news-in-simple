---
description: Create and test a new sector pack (e.g. /new-sector finance)
argument-hint: <sector-id> e.g. finance, ai-tech, real-estate
---
Repo: naeb-news-in-simple. Read CLAUDE.md first, especially the Sectors section. Create a new sector pack for: $ARGUMENTS

1. Run make new-sector ID=<id> to copy agent/sectors/_template/.
2. Fill agent/sectors/<id>/sector.yaml for readers in Saudi Arabia and the Gulf: names in Arabic and English, audience, countries_in_scope, keep_keywords and drop_keywords in Arabic and English (at least 25 each language), an impact_definition written for this sector's readers, score weights and puzzle_theme.
3. Fill agent/sectors/<id>/sources.yaml with at least 30 working RSS feeds: Saudi and Gulf outlets and regulators for this sector, global outlets, and Google News RSS searches in Arabic and English (use site: searches for Saudi sites without RSS). Do not reuse feeds that are only about another sector.
4. Add sector-specific style examples (5 good sentences per language) to agent/sectors/<id>/style_ar.md and style_en.md.
5. Run make sector-check ID=<id> and fix or drop dead feeds until at least 30 work and at least 50 candidates a week pass the keyword filter.
6. Run make fetch and make rank with SECTOR=<id> for this week and one past week (WEEK=...).

Do not change any shared engine code in agent/newsinsimple/ unless something is truly missing for every sector; if you must, say why.

Test it and show me the result: the sector-check report, and the top 3 for both weeks with scores and reasons, plus your honest view of whether this sector has enough Gulf news every week to fill an issue.
