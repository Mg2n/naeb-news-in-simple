// The sector list, generated from agent/sectors/*/sector.yaml by scripts/sectors.mjs.
import data from "../generated/sectors.json";

export type Lang = "ar" | "en";
export const LANGS: readonly Lang[] = ["ar", "en"];
type Pair = Record<Lang, string>;

export interface Sector {
  id: string;
  name: Pair;
  newsletter: Pair;
  audience: Pair;
  colors: { primary: string; background: string; text: string; accent: string };
  puzzle: { name: Pair; teaser: Pair; button: Pair };
}

export const SECTORS: readonly Sector[] = data.sectors;
export const DEFAULT_SECTOR: Sector = SECTORS.find((s) => s.id === data.default) ?? SECTORS[0]!;

export function getSector(id: string | undefined): Sector | undefined {
  return SECTORS.find((s) => s.id === id);
}

export function isLang(value: unknown): value is Lang {
  return value === "ar" || value === "en";
}

/** CSS custom properties for a sector's brand colours. */
export function brandStyle(sector: Sector): string {
  const c = sector.colors;
  return `--primary:${c.primary};--sand:${c.background};--ink:${c.text};--accent:${c.accent}`;
}
