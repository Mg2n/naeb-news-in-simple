# Generation checklist

Everything that must be true before a copy kit is ready to paste into Brevo. The project ends at the exported kit: sending, the Brevo account and the sending domain are handled outside this repo.

- **Checked by code**: `make kit-check SLUG=YYYY-MM-DD` runs all of these on the exported kit and prints PASS / FAIL / WARN per item (exit 1 on any FAIL). It runs the checks again from the draft rather than trusting content.json, and a failure you marked "reviewed, OK" counts as passed, with your note. `OFFLINE=1` skips the live link check.
- **Checked by you in the review app** (`make review`): judgement calls no code can make.

Do them in this order: review in the app, Export copy kit, `make backup`, `make kit-check`.

## Stories

| Item | Who | How |
|---|---|---|
| 3 stories in each language | code | kit-check "3 stories" (`TOP_N`); tests: `test_kit_check.py` |
| Each story has one source link, the same in both languages, and it answers | code | kit-check "one source link per story, answering": the `link` and `source` checks (`checks.check_links`, live GET); `test_a_dead_link_and_a_missing_credit_fail` |
| Every number in a story appears in its source article | code | kit-check "every number is in the source article": the `numbers` check; `test_the_checks_run_again_and_respect_reviewed_ok` |
| The news is this week's: no old article re-dated by its feed, no repeat of a recent issue, no guide or unchanged rule | code | at rank: the page date (`rank.stale_reason`), the repeat check against the last 8 issues (`rank.RepeatCheck`) and `new_this_week` (evergreen); in the draft, the `event date` check fails a story dated to a month over 60 days ago; tests: `test_stale.py` |
| Headline at most 8 words, body at most 60 words | code | kit-check "headline and body lengths": the `length` check (a long headline is a warning) |
| Numbers written the same way in both languages (3,700, 3.16) | code | kit-check "numbers formatted the same in both languages": the `number-format` check |
| Money outside Saudi stories names its currency | code | kit-check "money names its currency": the `currency` check |
| No open failure: each is fixed or marked "reviewed, OK" with a note | code | kit-check "no open failure"; the review app blocks the export too (`review.export_kit`); `test_reviewed_ok_is_saved_logged_and_unblocks_export` |
| Model checks done (factcheck and Arabic-English comparison, headlines included; the intros against the stories and the intro and meme in both languages), none pending or failed | code | kit-check "model checks done" (`content.json` `model_checks`, `checks_run`, no "could not run"); the app blocks the export while they run; `test_a_save_queues_the_model_checks_and_export_waits` |
| The 3 stories are the week's most useful for readers in Saudi Arabia and the Gulf, the Saudi story first | you | Read the issue page. The order rule is code (`write.home_first`, logged in report.md as "Order:") |
| Each story says what the article says: who, what, where, when, and "or" vs "and" | you | Open each source link next to the story. The model checks help but can miss things |
| The Arabic reads naturally, not like a translation; the English is plain | you | Read both emails side by side on the issue page |
| Each "reviewed, OK" note is a real reason | you | Checks panel and the review log at the end of report.md |

## Images

| Item | Who | How |
|---|---|---|
| Each story's photo chosen or "no photo", and every photo or logo card has its credit in kit.md | code | kit-check "each story's photo chosen or no photo, with its credit" (`photos.chosen`); `test_photo_logo_and_no_photo_switch_the_card` |
| The photo shows the story's subject (right model and generation, not the news site's own photo) | you | Photo picker on each story: the "Older generation" badge, the source link and the credit. Code keeps the article's own site out (`photos.same_site`) |
| The meme is picked and both captions are filled in | code | kit-check "meme picked" |
| The meme is funny, kind and about this week | you | Meme picker |
| Mishwar is there, and last week's solution (from the second issue on) | code | kit-check "Mishwar and last week's solution" (`kit.previous_issue`) |

## The kit

| Item | Who | How |
|---|---|---|
| The kit was exported after the last change | code | kit-check "kit is up to date" (`kit_outdated`, status) |
| Every kit file is there (cards, meme, logo, Mishwar, kit.md per language, both emails, both zips, next week's solution) | code | kit-check "every kit file there" (`kit_check.expected_files`); `test_missing_files_and_an_outdated_kit_fail` |
| Alt text on every image | code | kit-check "alt text on every image" (`build_email.email_problems`); also enforced by `make kit` |
| Each email under 100 KB | code | kit-check "each email under 100 KB" (`MAX_EMAIL_BYTES`); also enforced by `make kit` |
| Subject line and preview text in each kit.md (the subject at most 70 characters, else a warning) | code | kit-check "subject line and preview text in <lang>/kit.md" |
| Brevo's `{{ unsubscribe }}` tag in each email's footer | code | kit-check "Brevo's {{ unsubscribe }} tag in each email's footer" |
| A backup made since the export | code | kit-check "a backup made": a complete `data/backups/<sector>-<date>/` dated on or after the export (`make backup`; `test_backup.py`) |
| The kit's email preview (email_<lang>.html) looks right in a browser | you | Links on the Copy kit panel |
