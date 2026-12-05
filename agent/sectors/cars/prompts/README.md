Sector-specific prompt additions for cars.

- `<prompt>_notes.txt` (e.g. `rank_notes.txt`) is inserted into the shared `agent/prompts/<prompt>.txt` at `{{sector_notes}}`.
- A file with the same name as a shared prompt (e.g. `rank.txt`) replaces it completely. Avoid this unless the shared prompt cannot work for the sector.
