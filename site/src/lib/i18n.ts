// UI words for both languages. Sector words (names, newsletter names, puzzle copy) come from
// the sector packs, never from here.
import type { Lang } from "./sectors";

const ui = {
  ar: {
    dir: "rtl",
    otherLang: "English",
    tagline: "أهم 3 أخبار كل أسبوع، بلغة بسيطة. مجانًا في بريدك.",
    sectorsTitle: "النشرات",
    latestIssue: "أحدث عدد",
    noIssues: "العدد الأول قريبًا.",
    readIssue: "اقرأ العدد",
    allIssues: "كل الأعداد",
    archive: "الأرشيف",
    issue: "العدد",
    source: "المصدر",
    memeTitle: "ميم الأسبوع",
    subscribeTitle: "اشترك مجانًا",
    subscribeLead: "يصلك عدد واحد كل أحد. تقدر تلغي الاشتراك بضغطة واحدة.",
    email: "بريدك الإلكتروني",
    emailPlaceholder: "name@example.com",
    language: "لغة النشرة",
    langAr: "العربية",
    langEn: "English",
    langBoth: "الاثنتان",
    sector: "النشرة",
    subscribe: "اشترك",
    sending: "جارٍ الإرسال…",
    sent: "تم! افتح بريدك واضغط رابط التأكيد لتفعيل الاشتراك.",
    errEmail: "اكتب بريدًا إلكترونيًا صحيحًا.",
    errCaptcha: "انتظر لحظة حتى ينتهي التحقق، ثم حاول مرة أخرى.",
    errRate: "محاولات كثيرة. حاول بعد دقيقة.",
    errServer: "حدث خطأ. حاول مرة أخرى بعد قليل.",
    privacy: "الخصوصية",
    privacyNote: "نستخدم بريدك فقط لإرسال النشرة.",
    madeBy: "من صنع NaebAI",
    home: "الرئيسية",
    confirmedTitle: "تم تأكيد اشتراكك",
    confirmedBody: "شكرًا لك. سيصلك العدد القادم يوم الأحد.",
    confirmedInvalid: "رابط التأكيد غير صالح أو مستخدم من قبل. اشترك مرة أخرى إذا لزم.",
    unsubscribedTitle: "تم إلغاء اشتراكك",
    unsubscribedBody: "لن تصلك رسائل أخرى من هذه النشرة. نأسف لرحيلك.",
    unsubscribedInvalid: "رابط الإلغاء غير صالح. إذا ما زالت تصلك رسائل، راسلنا.",
    backHome: "العودة للرئيسية",
    // Mishwar
    puzzleHow:
      "اسحب من السيارة طريقًا واحدًا متصلًا يمر بالنقاط المرقمة بالترتيب، ويغطي كل المربعات، وينتهي عند العلم.",
    undo: "تراجع",
    reset: "من جديد",
    share: "شارك النتيجة",
    copied: "تم النسخ",
    solved: "أحسنت! وصلت في",
    time: "الوقت",
    cellsLeft: "مربعات متبقية",
    playPuzzle: "العب",
  },
  en: {
    dir: "ltr",
    otherLang: "العربية",
    tagline: "The week's 3 most important stories, in plain words. Free in your inbox.",
    sectorsTitle: "Newsletters",
    latestIssue: "Latest issue",
    noIssues: "First issue coming soon.",
    readIssue: "Read the issue",
    allIssues: "All issues",
    archive: "Archive",
    issue: "Issue",
    source: "Source",
    memeTitle: "Meme of the week",
    subscribeTitle: "Subscribe for free",
    subscribeLead: "One issue every Sunday. Unsubscribe in one click.",
    email: "Your email",
    emailPlaceholder: "name@example.com",
    language: "Newsletter language",
    langAr: "العربية",
    langEn: "English",
    langBoth: "Both",
    sector: "Newsletter",
    subscribe: "Subscribe",
    sending: "Sending…",
    sent: "Done! Check your inbox and click the confirmation link.",
    errEmail: "Please enter a valid email address.",
    errCaptcha: "Wait a moment for the check to finish, then try again.",
    errRate: "Too many tries. Please wait a minute.",
    errServer: "Something went wrong. Please try again shortly.",
    privacy: "Privacy",
    privacyNote: "We only use your email to send the newsletter.",
    madeBy: "Made by NaebAI",
    home: "Home",
    confirmedTitle: "You're subscribed",
    confirmedBody: "Thank you. The next issue arrives on Sunday.",
    confirmedInvalid: "This confirmation link is invalid or already used. Subscribe again if needed.",
    unsubscribedTitle: "You're unsubscribed",
    unsubscribedBody: "You won't get more emails from this newsletter. Sorry to see you go.",
    unsubscribedInvalid: "This unsubscribe link is invalid. If you still get emails, write to us.",
    backHome: "Back to home",
    puzzleHow:
      "Drag one continuous route from the car through the numbered checkpoints in order, filling every square, and finish at the flag.",
    undo: "Undo",
    reset: "Reset",
    share: "Share result",
    copied: "Copied",
    solved: "Well done! You made it in",
    time: "Time",
    cellsLeft: "squares left",
    playPuzzle: "Play",
  },
} as const;

export type UI = (typeof ui)[Lang];

export function t(lang: Lang): UI {
  return ui[lang];
}

const MONTHS = {
  ar: "يناير فبراير مارس أبريل مايو يونيو يوليو أغسطس سبتمبر أكتوبر نوفمبر ديسمبر".split(" "),
  en: "January February March April May June July August September October November December".split(" "),
};

/** "2026-12-06" as "6 ديسمبر 2026" / "6 December 2026" (Western digits, like the emails). */
export function longDate(slug: string, lang: Lang): string {
  const [y, m, d] = slug.split("-").map(Number);
  return `${d} ${MONTHS[lang][m! - 1]} ${y}`;
}
