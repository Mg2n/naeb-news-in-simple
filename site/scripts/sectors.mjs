// Generates src/generated/sectors.json from the agent's sector packs, so the site never
// assumes a single sector. Reads agent/sectors/*/sector.yaml and brand.yaml (folders starting
// with "_", like _template, are skipped) and agent/sectors/default.txt.
//
// astro.config.mjs runs this on every astro command (dev, build, check), so the list is
// always fresh. Run it by hand with: node scripts/sectors.mjs
import { mkdirSync, readdirSync, readFileSync, existsSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { parse } from "yaml";

const SITE_DIR = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const SECTORS_DIR = resolve(SITE_DIR, "../agent/sectors");
export const OUT_FILE = join(SITE_DIR, "src/generated/sectors.json");

// Same defaults as agent/newsinsimple/brand.py, so a blank brand.yaml still works.
const DEFAULT_COLORS = { primary: "#0F5C4C", background: "#F4EBDD", text: "#1E1E1E", accent: "#E8772E" };
const DEFAULT_PUZZLE = {
  name_ar: "مشوار",
  name_en: "Mishwar",
  teaser_ar: "لغز هذا الأسبوع جاهز. هل تقدر تحله؟",
  teaser_en: "This week's puzzle is ready. Can you solve it?",
  button_ar: "العب الآن",
  button_en: "Play now",
};
const ID = /^[a-z0-9][a-z0-9-]*$/;
const REQUIRED = ["id", "name_ar", "name_en", "newsletter_name_ar", "newsletter_name_en"];

function readYaml(path) {
  return existsSync(path) ? parse(readFileSync(path, "utf8")) ?? {} : {};
}

function loadSector(dir) {
  const raw = readYaml(join(SECTORS_DIR, dir, "sector.yaml"));
  const missing = REQUIRED.filter((k) => !raw[k]);
  if (missing.length) throw new Error(`agent/sectors/${dir}/sector.yaml: missing ${missing.join(", ")}`);
  if (raw.id !== dir || !ID.test(raw.id)) {
    throw new Error(`agent/sectors/${dir}/sector.yaml: id must be "${dir}" (lowercase, digits, -)`);
  }
  const brand = readYaml(join(SECTORS_DIR, dir, "brand.yaml"));
  const puzzle = { ...DEFAULT_PUZZLE, ...(brand.puzzle ?? {}) };
  const audience = raw.audience ?? {};
  return {
    id: raw.id,
    name: { ar: String(raw.name_ar), en: String(raw.name_en) },
    newsletter: { ar: String(raw.newsletter_name_ar), en: String(raw.newsletter_name_en) },
    audience: { ar: String(audience.ar ?? ""), en: String(audience.en ?? "") },
    colors: { ...DEFAULT_COLORS, ...(brand.colors ?? {}) },
    puzzle: {
      name: { ar: puzzle.name_ar, en: puzzle.name_en },
      teaser: { ar: puzzle.teaser_ar, en: puzzle.teaser_en },
      button: { ar: puzzle.button_ar, en: puzzle.button_en },
    },
  };
}

export function generateSectors() {
  const dirs = readdirSync(SECTORS_DIR, { withFileTypes: true })
    .filter((d) => d.isDirectory() && !d.name.startsWith("_") && !d.name.startsWith("."))
    .filter((d) => existsSync(join(SECTORS_DIR, d.name, "sector.yaml")))
    .map((d) => d.name)
    .sort();
  const sectors = dirs.map(loadSector);
  if (!sectors.length) throw new Error("No sector packs in agent/sectors/");
  const defaultFile = join(SECTORS_DIR, "default.txt");
  let defaultId = existsSync(defaultFile) ? readFileSync(defaultFile, "utf8").trim() : "";
  if (!sectors.some((s) => s.id === defaultId)) defaultId = sectors[0].id;
  const json = JSON.stringify({ default: defaultId, sectors }, null, 2) + "\n";
  mkdirSync(dirname(OUT_FILE), { recursive: true });
  // Only write on change, so astro dev does not reload in a loop.
  if (!existsSync(OUT_FILE) || readFileSync(OUT_FILE, "utf8") !== json) writeFileSync(OUT_FILE, json);
  return sectors.map((s) => s.id);
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  console.log(`Sectors: ${generateSectors().join(", ")} -> ${OUT_FILE}`);
}
