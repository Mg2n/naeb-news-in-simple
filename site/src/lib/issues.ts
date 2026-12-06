// Read published issues from the content collection.
import { getCollection, type CollectionEntry } from "astro:content";
import type { Lang } from "./sectors";

export type Issue = CollectionEntry<"issues">;

/** "cars/ar/2026-12-06" -> { sector, lang, slug } */
export function issueKey(entry: Issue): { sector: string; lang: Lang; slug: string } {
  const [sector, lang, slug] = entry.id.split("/") as [string, Lang, string];
  return { sector, lang, slug };
}

/** A sector's issues in one language, newest first. */
export async function getIssues(sector: string, lang: Lang): Promise<Issue[]> {
  const all = await getCollection("issues", (e) => {
    const k = issueKey(e);
    return k.sector === sector && k.lang === lang;
  });
  return all.sort((a, b) => b.data.slug.localeCompare(a.data.slug));
}

export function issueUrl(lang: Lang, sector: string, slug: string): string {
  return `/${lang}/${sector}/issues/${slug}`;
}

export function puzzleUrl(lang: Lang, sector: string, slug: string): string {
  return `/${lang}/${sector}/mishwar/${slug}`;
}
