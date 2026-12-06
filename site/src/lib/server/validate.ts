// Input checks for the subscriber API. No imports, so node --test can load it directly.

export type SubLang = "ar" | "en" | "both";

export function normalizeEmail(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const email = value.trim().toLowerCase();
  // Deliberately simple: one @, a dot in the domain, no spaces, sane length.
  if (email.length > 254 || !/^[^\s@<>()",;]+@[^\s@<>()",;]+\.[^\s@<>()",;]{2,}$/.test(email)) return null;
  return email;
}

export function parseLang(value: unknown): SubLang | null {
  return value === "ar" || value === "en" || value === "both" ? value : null;
}

/** Where to send a reader after confirm/unsubscribe: their language, Arabic for "both". */
export function pageLang(lang: string): "ar" | "en" {
  return lang === "en" ? "en" : "ar";
}

/** 32 random bytes as hex: unguessable confirm and unsubscribe tokens. */
export function newToken(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(32));
  return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}

export function isToken(value: unknown): value is string {
  return typeof value === "string" && /^[0-9a-f]{64}$/.test(value);
}

/** Compare secrets without leaking where they differ through timing. */
export function safeEqual(a: string, b: string): boolean {
  const x = new TextEncoder().encode(a);
  const y = new TextEncoder().encode(b);
  let diff = x.length ^ y.length;
  for (let i = 0; i < Math.max(x.length, y.length); i++) diff |= (x[i] ?? 0) ^ (y[i] ?? 0);
  return diff === 0;
}

export function json(body: unknown, status = 200, headers: Record<string, string> = {}): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store", ...headers },
  });
}

export function redirect(location: string): Response {
  return new Response(null, { status: 303, headers: { Location: location, "Cache-Control": "no-store" } });
}
