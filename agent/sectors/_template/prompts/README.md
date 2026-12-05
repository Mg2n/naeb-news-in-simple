Sector-specific prompt additions. Leave this folder empty unless the shared prompts need help.

- `<prompt>_notes.txt` (e.g. `rank_notes.txt`, `triage_notes.txt`) is inserted into the shared `agent/prompts/<prompt>.txt` at `{{sector_notes}}`. Use it for scoring examples for this sector.
- A file with the same name as a shared prompt (e.g. `rank.txt`) replaces it completely. Avoid this unless the shared prompt cannot work for the sector.
