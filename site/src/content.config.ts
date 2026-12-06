// Published issues: src/content/issues/<sector>/<lang>/<slug>.md, written by the agent's
// publish step (Phase 5). The entry id is "<sector>/<lang>/<slug>"; images live under
// public/issues/<sector>/<slug>/ as make build writes them.
import { defineCollection } from "astro:content";
import { glob } from "astro/loaders";
import { z } from "astro/zod";

const slug = z.string().regex(/^\d{4}-\d{2}-\d{2}$/, "slug is the Sunday send date, YYYY-MM-DD");
const url = z.url();
const sitePath = z.string().startsWith("/issues/");

const issues = defineCollection({
  loader: glob({
    pattern: "*/{ar,en}/*.md",
    base: "./src/content/issues",
    // Keep the path as the id (the loader would otherwise use the slug field, which repeats).
    generateId: ({ entry }) => entry.replace(/\.md$/, ""),
  }),
  schema: z.object({
    sector: z.string(),
    number: z.number().int().positive(),
    slug,
    date: z.coerce.date(),
    title: z.string(),
    intro: z.string(),
    stories: z
      .array(
        z.object({
          headline: z.string(),
          body: z.string(),
          image: sitePath,
          card_alt: z.string(),
          source_name: z.string(),
          source_url: url,
        }),
      )
      .min(1),
    meme: z.object({
      image: sitePath,
      alt: z.string(),
    }),
  }),
});

export const collections = { issues };
