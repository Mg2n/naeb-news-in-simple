---
description: Phase 1 - news engine (sources, fetch, dedupe, rank top 3)
---
Repo: naeb-news-in-simple. Read CLAUDE.md first. We are building the news engine for a weekly car-news newsletter for Saudi Arabia and the Gulf (Arabic + English editions). All AI runs locally through Ollama (model from OLLAMA_MODEL, default qwen3:14b).

1. Fill agent/sources.yaml with at least 30 car-news RSS feeds. Fields: name, url, lang (ar/en), region (saudi/gulf/global), weight (1-3). Include Saudi and Gulf outlets (for example Arab News, Saudi Gazette, Argaam, SPA, Asharq Al-Awsat, Arabian Business, Gulf News motoring, and Arabic car sites such as ArabGT, Motory and YallaMotor if they have feeds), global outlets (Reuters autos, Electrek, InsideEVs, Motor1, Autocar, Car and Driver), and Google News RSS search URLs in Arabic and English (e.g. "سيارات السعودية", "السيارات الكهربائية السعودية", "Saudi car market", "Ceer", "Lucid Saudi", "Saudi EV charging"). Add agent/scripts/test_sources.py that fetches every feed and reports item count and newest date; mark inactive any feed with 0 items.
2. agent/newsinsimple/fetch.py: pull all active feeds, keep items from the last 7 days in Asia/Riyadh time, drop items with no link or date, dedupe by URL and by title similarity above 0.8 (keep the higher-weight source), save to the articles table with status candidate. Log counts in and out with reasons.
3. agent/newsinsimple/rank.py + agent/prompts/rank.txt: for each candidate, ask Ollama for JSON scores 1-5 on gulf_relevance, impact (buyers, prices, safety, new launches, EVs, regulation), novelty, and simplicity (easy to explain), plus a one-line reason. Use Ollama's JSON format option and retry invalid JSON twice. Weighted total: gulf_relevance x2. Reject pure ads and minor trims. Pick the top 3, with at most 2 from outside the Gulf. Then download full text for the 3 picks with trafilatura (fallback: feed summary, flagged).
4. Wire `make fetch` and `make rank`, with a WEEK=YYYY-MM-DD option that uses Google News RSS after:/before: filters so we can rerun past weeks.
5. Add pytest tests for date filtering, dedupe and the score math (mock Ollama).

Test it and show me the result: run make fetch and make rank for this week and print the top 3 with scores and reasons.
