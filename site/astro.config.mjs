// @ts-check
import cloudflare from "@astrojs/cloudflare";
import { defineConfig } from "astro/config";

// Pages are prerendered (static). Only routes under src/pages/api/ will opt out
// with `export const prerender = false` and run on the Worker.
export default defineConfig({
  site: process.env.SITE_URL || "https://example.com",
  output: "static",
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
