// Every page in both languages: home, the static pages, and for each sector its home, archive,
// issues and puzzles. Each URL lists its other-language twin.
import type { APIRoute } from "astro";
import { getCollection } from "astro:content";
import { issueKey, issueUrl, puzzleUrl } from "../lib/issues";
import { LANGS, SECTORS, type Lang } from "../lib/sectors";

export const GET: APIRoute = async ({ site }) => {
  const base = site!;
  // Paths written once with {lang}; each becomes one <url> per language.
  const paths = ["", "/subscribe", "/privacy"];
  for (const s of SECTORS) paths.push(`/${s.id}`, `/${s.id}/issues`);
  const issues = await getCollection("issues");
  const pairs = new Map<string, { lastmod: string; langs: Set<Lang> }>();
  for (const issue of issues) {
    const { sector, lang, slug } = issueKey(issue);
    for (const make of [issueUrl, puzzleUrl]) {
      const key = make("ar", sector, slug).slice(3); // drop "/ar"
      const entry = pairs.get(key) ?? { lastmod: slug, langs: new Set<Lang>() };
      entry.langs.add(lang);
      pairs.set(key, entry);
    }
  }
  const urls: string[] = [];
  const url = (rest: string, langs: Iterable<Lang>, lastmod?: string) => {
    const list = [...langs];
    for (const lang of list) {
      const alts = list
        .map((l) => `<xhtml:link rel="alternate" hreflang="${l}" href="${new URL(`/${l}${rest}`, base)}"/>`)
        .join("");
      const mod = lastmod ? `<lastmod>${lastmod}</lastmod>` : "";
      urls.push(`<url><loc>${new URL(`/${lang}${rest}`, base)}</loc>${mod}${alts}</url>`);
    }
  };
  for (const p of paths) url(p, LANGS);
  for (const [rest, e] of pairs) url(rest, e.langs, e.lastmod);
  const xml = `<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" xmlns:xhtml="http://www.w3.org/1999/xhtml">
${urls.join("\n")}
</urlset>
`;
  return new Response(xml, { headers: { "Content-Type": "application/xml; charset=utf-8" } });
};
