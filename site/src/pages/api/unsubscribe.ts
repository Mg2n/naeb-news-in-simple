// /api/unsubscribe?token=  Unsubscribes that one sector's subscription.
// GET: the link in every email; one click, then on to /<lang>/unsubscribed.
// POST: RFC 8058 one-click from the mail client (List-Unsubscribe-Post:
// List-Unsubscribe=One-Click); answers 200 with no page.
import type { APIRoute } from "astro";
import { env } from "cloudflare:workers";
import { unsubscribe } from "../../lib/server/db";
import { isToken, json, pageLang, redirect } from "../../lib/server/validate";

export const prerender = false;

export const GET: APIRoute = async ({ url }) => {
  const token = url.searchParams.get("token");
  const sub = isToken(token) ? await unsubscribe(env.DB, token) : null;
  if (!sub) return redirect(`/ar/unsubscribed?status=invalid`);
  return redirect(`/${pageLang(sub.lang)}/unsubscribed?sector=${encodeURIComponent(sub.sector)}`);
};

export const POST: APIRoute = async ({ url }) => {
  const token = url.searchParams.get("token");
  const sub = isToken(token) ? await unsubscribe(env.DB, token) : null;
  return sub ? json({ ok: true }) : json({ ok: false, error: "token" }, 404);
};
