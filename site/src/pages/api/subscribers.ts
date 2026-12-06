// GET /api/subscribers?sector=<id>&status=active  (Authorization: Bearer SUBSCRIBERS_API_TOKEN)
// The sender's list for one sector: subscription id, email, lang and unsub_token.
import type { APIRoute } from "astro";
import { env } from "cloudflare:workers";
import { getSector } from "../../lib/sectors";
import { listSubscriptions, type Status } from "../../lib/server/db";
import { json, safeEqual } from "../../lib/server/validate";

export const prerender = false;

const STATUSES: Status[] = ["pending", "active", "unsubscribed", "bounced"];

export const GET: APIRoute = async ({ request, url }) => {
  const expected = env.SUBSCRIBERS_API_TOKEN;
  const given = (request.headers.get("Authorization") ?? "").replace(/^Bearer\s+/i, "");
  if (!expected || !given || !safeEqual(given, expected)) {
    return json({ error: "unauthorized" }, 401, { "WWW-Authenticate": "Bearer" });
  }
  const sector = getSector(url.searchParams.get("sector") ?? undefined);
  if (!sector) return json({ error: "sector is required and must be a known sector id" }, 400);
  const status = (url.searchParams.get("status") ?? "active") as Status;
  if (!STATUSES.includes(status)) return json({ error: `status must be one of ${STATUSES.join(", ")}` }, 400);
  const subscribers = await listSubscriptions(env.DB, sector.id, status);
  return json({ sector: sector.id, status, count: subscribers.length, subscribers });
};
