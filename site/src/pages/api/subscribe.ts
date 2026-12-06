// POST /api/subscribe  (form or JSON: email, sector, lang, cf-turnstile-response, source)
// Creates or reuses the subscriber, makes a pending subscription for the sector and sends the
// confirmation email in the chosen language. Rate-limited by IP.
// Replies {ok: true} or {ok: false, error: "email" | "sector" | "lang" | "captcha" | "rate" | "server"}.
import type { APIRoute } from "astro";
import { env } from "cloudflare:workers";
import { getSector } from "../../lib/sectors";
import { upsertSubscription } from "../../lib/server/db";
import { confirmationEmail, sendConfirmation } from "../../lib/server/email";
import { verifyTurnstile } from "../../lib/server/turnstile";
import { json, normalizeEmail, parseLang } from "../../lib/server/validate";

export const prerender = false;

async function readBody(request: Request): Promise<Record<string, unknown>> {
  const type = request.headers.get("Content-Type") ?? "";
  if (type.includes("application/json")) return ((await request.json().catch(() => ({}))) ?? {}) as Record<string, unknown>;
  const form = await request.formData().catch(() => null);
  return form ? Object.fromEntries([...form.entries()].map(([k, v]) => [k, typeof v === "string" ? v : ""])) : {};
}

export const POST: APIRoute = async ({ request }) => {
  const ip = request.headers.get("CF-Connecting-IP");
  const { success } = await env.SUBSCRIBE_LIMITER.limit({ key: ip ?? "unknown" });
  if (!success) return json({ ok: false, error: "rate" }, 429);

  const body = await readBody(request);
  const email = normalizeEmail(body.email);
  if (!email) return json({ ok: false, error: "email" }, 400);
  const sector = getSector(typeof body.sector === "string" ? body.sector : undefined);
  if (!sector) return json({ ok: false, error: "sector" }, 400);
  const lang = parseLang(body.lang);
  if (!lang) return json({ ok: false, error: "lang" }, 400);
  const token = body["cf-turnstile-response"] ?? body.turnstile;
  if (!env.TURNSTILE_SECRET) {
    console.error("TURNSTILE_SECRET is not set");
    return json({ ok: false, error: "server" }, 500);
  }
  if (typeof token !== "string" || !token || !(await verifyTurnstile(token, env.TURNSTILE_SECRET, ip))) {
    return json({ ok: false, error: "captcha" }, 400);
  }
  const source = (typeof body.source === "string" ? body.source : "site").slice(0, 40);

  try {
    const { sub, needsConfirm } = await upsertSubscription(env.DB, email, sector.id, lang, source);
    if (needsConfirm) {
      const confirmUrl = new URL(`/api/confirm?token=${sub.confirm_token}`, request.url).href;
      await sendConfirmation(confirmationEmail(email, sector, lang, confirmUrl), env.BREVO_API_KEY, env.SENDER_EMAIL);
    }
  } catch (e) {
    console.error("subscribe failed:", e);
    return json({ ok: false, error: "server" }, 500);
  }
  // The same answer whether the address was new, pending or already active, so the form does
  // not reveal who is subscribed.
  return json({ ok: true });
};
