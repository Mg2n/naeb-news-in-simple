// D1 queries for subscribers and their per-sector subscriptions (migrations/0001_subscribers.sql).
import { newToken, type SubLang } from "./validate";

export type Status = "pending" | "active" | "unsubscribed" | "bounced";

export interface Subscription {
  id: number;
  subscriber_id: number;
  email: string;
  sector: string;
  lang: SubLang;
  status: Status;
  confirm_token: string;
  unsub_token: string;
}

const SELECT = `SELECT s.id, s.subscriber_id, p.email, s.sector, s.lang, s.status, s.confirm_token, s.unsub_token
  FROM subscriptions s JOIN subscribers p ON p.id = s.subscriber_id`;

const NOW = "strftime('%Y-%m-%dT%H:%M:%SZ', 'now')";

/**
 * Create or reuse the subscriber and their subscription to `sector`.
 * Returns the subscription and whether a confirmation email should go out: yes for a new,
 * still pending, unsubscribed or bounced subscription (the last two go back to pending with a
 * fresh confirm token); no for one that is already active. The language is always updated.
 */
export async function upsertSubscription(
  db: D1Database,
  email: string,
  sector: string,
  lang: SubLang,
  source: string,
): Promise<{ sub: Subscription; needsConfirm: boolean }> {
  await db
    .prepare("INSERT INTO subscribers (email, signup_source) VALUES (?, ?) ON CONFLICT (email) DO NOTHING")
    .bind(email, source)
    .run();
  const person = await db.prepare("SELECT id FROM subscribers WHERE email = ?").bind(email).first<{ id: number }>();
  if (!person) throw new Error("subscriber row missing after insert");

  const existing = await db
    .prepare(`${SELECT} WHERE s.subscriber_id = ? AND s.sector = ?`)
    .bind(person.id, sector)
    .first<Subscription>();
  if (!existing) {
    await db
      .prepare("INSERT INTO subscriptions (subscriber_id, sector, lang, confirm_token, unsub_token) VALUES (?, ?, ?, ?, ?)")
      .bind(person.id, sector, lang, newToken(), newToken())
      .run();
  } else if (existing.status === "active" || existing.status === "pending") {
    // Keep the pending confirm token, so the first email's link still works.
    await db.prepare("UPDATE subscriptions SET lang = ? WHERE id = ?").bind(lang, existing.id).run();
  } else {
    await db
      .prepare(
        "UPDATE subscriptions SET lang = ?, status = 'pending', confirm_token = ?, unsubscribed_at = NULL WHERE id = ?",
      )
      .bind(lang, newToken(), existing.id)
      .run();
  }
  const sub = await db
    .prepare(`${SELECT} WHERE s.subscriber_id = ? AND s.sector = ?`)
    .bind(person.id, sector)
    .first<Subscription>();
  if (!sub) throw new Error("subscription row missing after upsert");
  return { sub, needsConfirm: sub.status === "pending" };
}

/**
 * Pending -> active. Clicking the link again (or a mail scanner opening it first) is fine: an
 * active subscription is returned as is. Null for an unknown token or a closed subscription.
 */
export async function confirm(db: D1Database, token: string): Promise<Subscription | null> {
  const sub = await db.prepare(`${SELECT} WHERE s.confirm_token = ?`).bind(token).first<Subscription>();
  if (!sub || sub.status === "unsubscribed" || sub.status === "bounced") return null;
  if (sub.status === "pending") {
    await db
      .prepare(`UPDATE subscriptions SET status = 'active', confirmed_at = ${NOW} WHERE id = ?`)
      .bind(sub.id)
      .run();
  }
  return { ...sub, status: "active" };
}

/**
 * Any status -> unsubscribed, for this one sector. The confirm token is replaced, so an old
 * confirmation link cannot switch it back on. Null for an unknown token.
 */
export async function unsubscribe(db: D1Database, token: string): Promise<Subscription | null> {
  const sub = await db.prepare(`${SELECT} WHERE s.unsub_token = ?`).bind(token).first<Subscription>();
  if (!sub) return null;
  if (sub.status !== "unsubscribed") {
    await db
      .prepare(
        `UPDATE subscriptions SET status = 'unsubscribed', unsubscribed_at = ${NOW}, confirm_token = ? WHERE id = ?`,
      )
      .bind(newToken(), sub.id)
      .run();
  }
  return { ...sub, status: "unsubscribed" };
}

export async function listSubscriptions(
  db: D1Database,
  sector: string,
  status: Status,
): Promise<{ id: number; email: string; lang: SubLang; unsub_token: string }[]> {
  const { results } = await db
    .prepare(
      `SELECT s.id, p.email, s.lang, s.unsub_token FROM subscriptions s JOIN subscribers p ON p.id = s.subscriber_id
       WHERE s.sector = ? AND s.status = ? ORDER BY s.id`,
    )
    .bind(sector, status)
    .all<{ id: number; email: string; lang: SubLang; unsub_token: string }>();
  return results;
}
