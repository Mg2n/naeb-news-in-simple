// @ts-check
import cloudflare from "@astrojs/cloudflare";
import { defineConfig } from "astro/config";
import { generateSectors } from "./scripts/sectors.mjs";

// The sector list (agent/sectors/*/sector.yaml) is generated into src/generated/sectors.json
// on every astro command, so a new sector pack shows up without a code change.
generateSectors();

// Pages are prerendered (static). Only routes under src/pages/api/ opt out with
// `export const prerender = false` and run on the Worker.
// SITE_URL is the public address (https://<worker>.<account>.workers.dev until launch); it is
// used for canonical links, Open Graph images, the sitemap and robots.txt.
export default defineConfig({
  site: process.env.SITE_URL || "http://localhost:8787",
  output: "static",
  trailingSlash: "ignore",
  // Images are processed at build time, so no Cloudflare Images binding is needed.
  adapter: cloudflare({ imageService: "compile" }),
  // No logins on this site, so no sessions (and no KV namespace to provision).
  session: false,
  i18n: {
    defaultLocale: "ar",
    locales: ["ar", "en"],
    routing: {
      prefixDefaultLocale: true,
    },
  },
});
