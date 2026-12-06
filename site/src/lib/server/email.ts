// The confirmation email, sent through the Brevo transactional API. Without BREVO_API_KEY it is
// printed to the terminal instead (local development and tests).
import type { Sector } from "../sectors";
import type { SubLang } from "./validate";

export interface ConfirmEmail {
  to: string;
  subject: string;
  confirmUrl: string;
  text: string;
  html: string;
  fromName: string;
}

const words = {
  ar: {
    subject: (n: string, s: string) => `أكّد اشتراكك في ${n} (${s})`,
    hello: "مرحبًا،",
    body: (n: string, s: string) => `اضغط الرابط لتأكيد اشتراكك في نشرة ${n}: ${s}. لن نرسل لك أي عدد قبل التأكيد.`,
    button: "تأكيد الاشتراك",
    ignore: "إذا لم تطلب الاشتراك، تجاهل هذه الرسالة ولن يصلك شيء.",
  },
  en: {
    subject: (n: string, s: string) => `Confirm your ${n} subscription (${s})`,
    hello: "Hello,",
    body: (n: string, s: string) => `Click the link to confirm your subscription to ${n}: ${s}. We send nothing until you confirm.`,
    button: "Confirm subscription",
    ignore: "If you did not sign up, ignore this email and you will get nothing more.",
  },
};

const escape = (s: string) => s.replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);

export function confirmationEmail(to: string, sector: Sector, lang: SubLang, confirmUrl: string): ConfirmEmail {
  const langs = lang === "both" ? (["ar", "en"] as const) : ([lang] as const);
  const first = langs[0];
  const subject = words[first].subject(sector.newsletter[first], sector.name[first]);
  const parts = langs.map((l) => {
    const w = words[l];
    const n = sector.newsletter[l];
    const s = sector.name[l];
    return { l, w, n, s };
  });
  const text = parts.map(({ w, n, s }) => `${w.hello}\n\n${w.body(n, s)}\n\n${confirmUrl}\n\n${w.ignore}`).join("\n\n----\n\n");
  const c = sector.colors;
  const blocks = parts
    .map(
      ({ l, w, n, s }) => `<div dir="${l === "ar" ? "rtl" : "ltr"}" lang="${l}" style="text-align:${l === "ar" ? "right" : "left"};padding:16px 0;">
<p style="margin:0 0 12px;">${escape(w.hello)}</p>
<p style="margin:0 0 20px;">${escape(w.body(n, s))}</p>
<p style="margin:0 0 20px;"><a href="${escape(confirmUrl)}" style="display:inline-block;background:${c.accent};color:#fff;padding:12px 24px;border-radius:8px;text-decoration:none;font-weight:700;">${escape(w.button)}</a></p>
<p style="margin:0;color:#5F5A52;font-size:14px;">${escape(w.ignore)}</p></div>`,
    )
    .join('<hr style="border:0;border-top:1px solid #E6DED0;">');
  const html = `<!DOCTYPE html><html dir="${first === "ar" ? "rtl" : "ltr"}" lang="${first}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>${escape(subject)}</title></head>
<body style="margin:0;background:${c.background};"><table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr><td align="center" style="padding:24px 8px;">
<table role="presentation" width="560" cellpadding="0" cellspacing="0" style="max-width:560px;width:100%;background:#fff;border-radius:12px;"><tr><td style="padding:8px 24px 16px;font-family:'IBM Plex Sans Arabic',Tahoma,Arial,sans-serif;font-size:16px;line-height:26px;color:${c.text};">
${blocks}
</td></tr></table></td></tr></table></body></html>`;
  return { to, subject, confirmUrl, text, html, fromName: sector.newsletter[first] };
}

/** Send through Brevo, or print to the terminal when there is no API key. */
export async function sendConfirmation(
  email: ConfirmEmail,
  apiKey: string | undefined,
  senderEmail: string | undefined,
): Promise<void> {
  if (!apiKey) {
    console.log(
      [
        "",
        "──── Confirmation email (BREVO_API_KEY is empty: printed, not sent) ────",
        `To:      ${email.to}`,
        `From:    ${email.fromName} <${senderEmail || "(SENDER_EMAIL not set)"}>`,
        `Subject: ${email.subject}`,
        `Confirm: ${email.confirmUrl}`,
        "",
        email.text,
        "────────────────────────────────────────────────────────────────────────",
        "",
      ].join("\n"),
    );
    return;
  }
  if (!senderEmail) throw new Error("SENDER_EMAIL is not set (wrangler.jsonc vars)");
  const res = await fetch("https://api.brevo.com/v3/smtp/email", {
    method: "POST",
    headers: { "api-key": apiKey, "Content-Type": "application/json", Accept: "application/json" },
    body: JSON.stringify({
      sender: { email: senderEmail, name: email.fromName },
      to: [{ email: email.to }],
      subject: email.subject,
      htmlContent: email.html,
      textContent: email.text,
      tags: ["confirm"],
    }),
  });
  if (!res.ok) throw new Error(`Brevo ${res.status}: ${(await res.text()).slice(0, 300)}`);
}
