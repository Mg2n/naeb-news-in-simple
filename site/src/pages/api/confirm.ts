// GET /api/confirm?token=  The link in the confirmation email: pending -> active, then on to
// /<lang>/confirmed (or ?status=invalid for a bad link).
import type { APIRoute } from "astro";
import { env } from "cloudflare:workers";
import { confirm } from "../../lib/server/db";
import { isToken, pageLang, redirect } from "../../lib/server/validate";

export const prerender = false;

export const GET: APIRoute = async ({ url }) => {
  const token = url.searchParams.get("token");
  const lang = url.searchParams.get("lang") === "en" ? "en" : "ar";
  const sub = isToken(token) ? await confirm(env.DB, token) : null;
  if (!sub) return redirect(`/${lang}/confirmed?status=invalid`);
  return redirect(`/${pageLang(sub.lang)}/confirmed?sector=${encodeURIComponent(sub.sector)}`);
};
