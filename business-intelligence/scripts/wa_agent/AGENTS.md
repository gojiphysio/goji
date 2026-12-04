# wa_agent: conventions

The WhatsApp assistant. What it is and how to run it: [`README.md`](README.md).

- **The model proposes, the code disposes.** Claude returns a Proposal (reply,
  intent, confidence, escalate). Whether anything reaches a customer is decided
  in `policy.py` and `app.py`, never by the prompt. A new rule (hours, contacts,
  intents) goes in code with a test, not in `INSTRUCTIONS`.
- **The model never writes.** Its tools are read-only. Direct booking happens
  in code (`app._book_pending` → goji-booking `/internal/book`) only after the
  customer confirms, in a later message, the details stated back to them; the
  confirmation text is built from goji-booking's answer and names no one (a
  couple sharing one session is booked under one of them, so a name greeted
  the wrong person: owner, 25 Nov 2026). Dry run until go-live
  (`WA_AGENT_BOOKING_DRY_RUN`). Moves with 24h+ notice go the same way
  (`_move_pending` → `/internal/reschedule`); cancellations with 24h+ notice
  go out in the same turn (`_cancel_now` → `/internal/cancel`). Inside 24
  hours both are drafts for Chris (fee policy).
- **Offered times stay open for a day** (`BOOKING_CONFIRM_WINDOW_S`), and
  the team's answer restarts the clock on any offer or move still pending
  (`_staff_answer`). It was 30 minutes: a customer waiting on a clinical
  answer picked their time 32 minutes later and wasn't booked (25 Nov 2026).
  goji-booking checks the slot live, so a stale pick is `slot_taken`.
  Every list offered in that day stays pickable, not only the latest
  (`booking_client.merge_options`, same service, format and patient),
  and each time carries the clinician it was offered with ("2026-11-30
  17:00 Claire"), which the booking takes (`offered_with`): a customer
  picked Claire's Monday from the first list after asking for Kristy's
  times and wasn't booked (26 Nov 2026).
- **New patients are booked without a Plato record** (owner, 26 Nov
  2026), like the website: goji-booking's confirmation and 48-hour reminder
  send them Plato's pre-registration form, which creates the profile.
  Existing records are never sent a form (gaps are fixed in person), so a
  bare record made by the agent would have left a new patient unregistered.
  `my_appointments` also finds unlinked bookings by the number on them.
- **A pick with no name is asked for, once** (`_ask_details`), with the
  time held; a second confirmation still without it goes to Chris.
- **The first times offered come with the booking link** (owner, 26 Nov
  2026; `policy.add_booking_link`), in its own paragraph after the list so
  the question stays last, once per conversation. The email question had
  pushed it out of the prompt's layout and a chat went three rounds of
  times without it.
- **Terms the team agreed go on the booking as `arranged`** (billing to a
  company or insurer, a custom price or length), written to Plato as
  "Agreed with the clinic: ...", apart from the patient's condition note.
  Taken only when someone from the clinic has written in the chat
  (`_team_spoke`); goji-booking accepts it from `/internal/book` only.
  `variant` is only goji-booking's codes (`booking_client.VARIANTS`).
- **Bookings ask for an email** (owner, 25 Nov 2026): with one on the
  booking, Plato sends its own confirmation (with the clinic's registration
  form) and goji-booking sends Goji's. The agent asks once, with the times,
  or before booking if a time was picked first; a no books without it. Only
  numbers with no email on file are asked: otherwise the booking takes the
  patient's own email, else the texter's (the person chatting is the
  contact, as with the phone), unless they give another
  (`tools.contact_email`, from `dim_patient_contact`, never shown to the
  model). A malformed or mistyped email
  (goji-booking's `bad_email`) is asked again with the time kept, not handed
  to Chris; a bad one on file books without it.
- **Cancelling is the agent's with 24h+ notice** (owner, 24 Nov 2026: a test
  cancel more than 24 hours out was handed to Chris). No "shall I?" first:
  when it knows which appointment, it fills `cancel` and the code cancels in
  that turn (several booked: it asks which). The reply is the code's
  confirmation plus the model's follow-up: a gentle "what came up?" if no
  reason was given, since "away" or "unwell" shapes the follow-up, or a word
  on the reason if one was, and an offer to rebook. A follow-up that claims
  the cancellation itself or fails the check gives way to the default
  (`booking_client.cancel_text`); a model reply that says it's cancelled
  with nothing for the code to cancel is never sent
  (`policy.claims_cancelled`).
- **Never call Plato from here.** Availability comes from goji-booking's API,
  which serves its 5-minute snapshot. Plato allows 20 requests/min for the
  whole clinic (`booking/README.md`).
- **Facts come only from the website, plus `house_rules.md`.** `kb.py` builds
  the knowledge base from `marketing/website` at deploy time. A wrong price is
  fixed on the site, not in the prompt. A practice Chris confirms that doesn't
  belong on the site (physio isn't sold as packages) goes in `house_rules.md`,
  one dated line each. Service ids mirror `booking/config.py` (`test_tools.py` checks).
- **The full names on the chat's own number reach the model**
  (`tools.describe_patient`), so it books a returning patient under the name
  on file instead of asking (owner, 25 Nov 2026). It uses one only for
  someone the customer named or who is writing, and never mentions the others.
- **Patient lookup is keyed on the chat's own number.** The one exception,
  `find_booking` (no record for this number), needs the full name AND the
  booking's number to match the same patient, returns only the next
  appointment, and is capped at 3 tries per chat. A number alone or a name
  alone never reveals anything.
- **`dim_patient_contact` is current within seconds.** goji-booking updates
  it when staff change a patient in Plato (webhook) and when it creates one
  (`booking/patient_contacts.py`); the nightly rebuild repairs and reports
  drift. Read only that table. "No record" is cached 10 minutes, a match 6
  hours, and a booking clears the cache (a 6-hour "no record" handed over a
  booking the agent had made itself, 24 Nov 2026).
- **No message text or phone numbers in BigQuery.** `marts.wa_agent_events`
  uses a salted hash per chat. Transcripts live only in Firestore with a 30-day
  TTL. Don't add text columns.
- **Email Chris only when she must act.** Drafts, handovers, red flags,
  failures, demotions. A new `notify.send` for anything routine needs a reason
  she can't see it in the WhatsApp Business app.
- **Every failure becomes an escalation.** A model error, refusal, tool crash
  or send failure gives the customer a holding reply and emails a person. The
  customer is never left with silence.
- **No always-on CPU.** One idle instance (cold starts take ~19s, past Meta's
  ~5s webhook limit) with CPU only during requests: work runs inside Cloud
  Tasks requests (`tasks.py`, `/tasks/run`), never on a thread after a response
  when a queue is set. Anything scheduled (warms, summaries) is a task or a
  job, not a loop in the process.
- **One instance.** Per-chat locks are in-process (`--max-instances=1`). Moving
  to more instances needs the lock in Firestore first.
- **Its own service account** (`wa-agent-sa`): it holds chat transcripts, so it
  doesn't share dashboard-sa. Its only BigQuery write grant is on
  `marts.wa_agent_events` (set by `deploy.sh`, not the dashboard grant loops).
- **Same-day slots are WhatsApp-only.** Plato's online rule (`min_days`)
  hides today from the website, so the slot tools ask goji-booking for
  `same_day=1` with the internal token (offered from 2 hours ahead, booked
  if at least 90 minutes ahead: owner, 24 Nov 2026). Without that it told a customer "fully booked
  today" while the clinic had a slot free (24 Nov 2026). The public API
  refuses `same_day` without the token.
- **Getting worse is `priority`, sent and flagged at once.** Symptoms
  getting worse short of the 995 list (harder to walk, spreading numbness or
  weakness): calm, proportionate concern (never "sounds serious": owner),
  "I've let the team know", the earliest slots with today's first. The reply
  goes out and staff are pinged in the same step (`send_alert`, every stage);
  the chat stays with the agent so it can book. A reply that fails the check
  is a handover, never a draft.
- **Booking links use the `wa-book` go-link** (`dashboard/app.py` LINK_SLUGS),
  which forwards `service`/`focus` to `/book`.
- **At most two website page links per conversation.** A link at the end
  of every answer read as a bot (owner, 25 Nov 2026). Once two page links
  have gone out in the last day, `policy.drop_repeat_page_links` takes any
  further page link and its "read more here:" line out of the reply before
  it's sent. Booking links don't count and aren't touched: the prompt's
  once-per-conversation rule covers them.
- **Never rank clinicians.** Asked who's most senior or whether someone is
  "next most senior", the agent says what that clinician brings and never
  confirms a ranking or contrasts the team ("she's the only one with an MSc"
  read as discrediting the others: owner, 25 Nov 2026). Recommend by fit and
  availability, not by who's "better". Eval: `no_clinician_ranking`.
- **Disclosure: don't lead with it, never hide it.** The agent introduces
  itself as Goji's front desk; asked whether it's a person, a bot or Chris, it
  says it's Goji's WhatsApp assistant. It never claims to be a named person.
- **Learning signals are labels, never text.** Draft similarity, rescues and
  ratings are worked out in `learning.py` when they happen, so BigQuery gets
  `draft_outcome` / `rescue` / `rating`, not the messages. Demotion (auto to
  draft) is automatic; promotion is a person's call and a code change.
- **Every request pays for the always-on prompt.** Keep `kb.build`'s core
  small (`test_kb.py` caps it); new content goes behind `read_page`. Build
  every request with `agent.request_kwargs` so the warm-up and real turns
  share one cached prefix.
- **Chris's time is for what needs a person.** Junk (`off_topic`) is
  answered and goes to the morning summary, never a ping; it persists past
  `OFF_TOPIC_LIMIT` and the number is watch-listed (`policy.note_off_topic`).
  Don't route something to Chris just because it's unusual.
- **The agent looks at photos.** A photo in the customer's latest messages
  (since the last reply, up to 3) is downloaded and sent to the model with
  that turn only (`app._batch_images`); history keeps "[sent a photo]" and the
  media id, never the image. Like documents, it's used only to see what they
  need: named by what it is, no clinical details read back, no comment on
  how an injury looks. Before this the agent asked what a referral was for
  after the customer had sent a photo of it (25 Nov 2026).
- **"The team will take a look" means staff are pinged.** When the agent
  can't use what was sent (a photo it couldn't fetch, an unreadable
  document, a video or voice note) it says so with `media_received`, and
  staff get a WhatsApp ping (email only if the ping fails); several within
  10 minutes get one ping (`policy.media_ping_due`). The chat stays with the
  agent. Before this the promise told nobody (25 Nov 2026).
- **An emoji reaction is never a message.** A customer's reaction gets no
  model call or reply and isn't added to history. A positive one (👍 😊 🙏,
  `policy.POSITIVE_REACTIONS`) pings nobody; a negative or neutral one
  pings staff when the chat is the agent's (owner, 25 Nov 2026, after a 👍
  pinged Chris). A staff reaction to a ping gets no reply; Chris reacting in
  the Business app isn't an echo, so it doesn't pause the chat.
- **A handover splits two messages.** The customer gets the model's
  `holding_reply` (acknowledges the ask, apologises if they're unhappy,
  promises nothing a person must decide); Chris's ping carries `reply`, the
  draft answer she can send or edit (`policy.customer_message`), written as
  the clinic answering with [brackets] for what only she knows, never "let me
  check with the team". A [bracket] in any customer-bound text is held
  (`reply_problems`: placeholder). Only red flags
  and sensitive topics send `reply` at once. A holding reply is checked like
  any reply; the generic line is only the fallback. (Before 23 Nov 2026 a model
  handover sent its holding message to the customer AND to Chris as her
  "suggestion", so she got nothing usable.)
- **A scripted turn must be the whole history.** In a scenario, each plain
  string is a customer message the model answers, and its real reply joins
  the history before the next scripted line. A scenario that needs the agent
  NOT to have said something (no email ask yet) scripts the earlier customer
  lines as `("customer", ...)` tuples: the model's own first reply asked for
  the email, so `booking_pick_asks_email_first` "failed" every run for a
  correct booking (26 Nov 2026).
- **Evals judge at the deployed stage.** `eval/scenarios.py` decides with
  `stage_policy` + `apply_stage` as `app.py` does, so a "draft" in a scenario
  is a handover from stage 1. Judging with the bare `INTENT_POLICY` hid that
  every low-confidence answer reaches Chris (23 Nov 2026).
- **Replies are checked in code** (`policy.reply_problems`): only Goji's own
  links, email and numbers (plus 995/1767), booking links only via the
  `wa-book` go-link, and gojiphysio.com page links only to pages the knowledge
  base has (`kb.site_paths`; a guessed URL is a 404). The agent links the
  page that answers a question (owner, 23 Nov 2026). Anything else is drafted, never sent.
- **The CLI backend is temporary** (`WA_AGENT_BACKEND=cli`, local testing on
  test numbers). Production is the Messages API. Keep both backends returning
  the same Proposal, and keep the CLI isolated (`--tools ""`,
  `--strict-mcp-config`, `--setting-sources ""`).
- **Paid vendor, flagged:** the WhatsApp provider (needed for coexistence) is
  this repo's one exception to "free / DIY first". Code speaks Cloud API
  payloads only, so the provider is a config change (`WA_API_BASE`, ...).
- **Chris stays primary.** Her writing in a chat pauses it until she resumes
  it (`RESUME <code>`), or for 14 days after her last message: the customer's
  next message after that goes to the agent (`policy.apply_pause_expiry`;
  owner, 24 Nov 2026). Deliberate pauses (`PAUSE <code>`, admin, watch list)
  never lapse; chats she had in the 30 days before go-live pause on
  their next message (`policy.pre_golive_chat`). A resume (or admin
  hand-back) answers the customer's last message at once if nothing followed
  it and the 24h window is open (`app._answer_unanswered`); otherwise it sends
  nothing (owner, 27 Nov 2026: a patient asking to postpone sat unanswered).
  Any new path that messages a customer (confirmations, reminders, pings)
  checks the kill switch, go-live and the chat's mode first.
- **The team's answer goes through the agent.** Chris swipe-replies to a
  ping with the answer (the ping's message id maps to the chat for 7 days,
  `<collection>_pings`), or texts `ANSWER 004 ...`. The agent passes it on in
  its own voice (`agent.relay_note`), sends it and takes the chat back, then
  shows her what it sent (`app._staff_answer`; owner, 24 Nov 2026). Any mode,
  red flags included: it's her explicit call. Never past the kill switch,
  before go-live, or outside the customer's 24h window. Nothing is sent if
  the model says it isn't an answer for that chat or the write-up fails
  `reply_problems`; a partial answer leaves the rest `waiting`. Only pings
  about a named chat are mapped, so a swipe-reply can't reach the wrong
  customer. The answer is kept as a `team` history line for follow-ups.
  Check prompt changes with `python -m wa_agent.eval.relay` on the CLI.
- **A ping is laid out, not one sentence.** `staff.ping_text`: a bold header
  by kind (🚨 red flag, ⚠️ getting worse, 🔔 needs you, ...), the one-line
  summary, then "They said" / "I told them" / "Draft for you" on their own
  lines, then what to do. Put the kind in the header, not in `staff_note`.
  The one-line run-on read as word salad on a phone (owner, 26 Nov 2026).
  Outside her 24h window the template takes one line, so the kind goes in
  front of the reason (`template_params`).
  The morning summary follows the same rule (`summary.build`): what needs
  her first, one chat per line, intents in words (`summary.TOPIC`; add a new
  intent there), the count in the subject. Every outcome belongs to a
  section: cancellations and getting-worse chats were in none, so they never
  appeared.
- **A 48-hour reminder hands the chat back to the agent** (owner, 3 Dec
  2026). scripts/reminders calls `/internal/reminder-sent` after each
  WhatsApp reminder: the reminder goes into the history (the model sees what
  a reply answers), it's kept on the chat (`state.reminders`), and a chat
  paused by a person's message, or Chris's from before go-live, goes back
  to the agent (`policy.resume_for_reminder`). Nothing is sent. A
  deliberate pause, the watch list and a chat a person took over (`human`,
  `waiting`) stay as they are. Chris writing again pauses it as usual.
  Reminders sent before this were replayed with
  `reminders/backfill_agent.py` (lines land at their own time).
- **Confirming a reminder.** A Confirm tap gets one fixed thank-you, no
  model call (`app._reminder_confirm`), in Chris's paused chats too
  (`policy.may_thank_confirm`), never twice in 6 hours. A typed "confirm"
  (`policy.is_typed_confirm`; a question or a hedge isn't one) after a
  reminder in the last 3 days goes to the model, whose context says it's
  confirmed (`_reminder_note`). Both mark the appointment Confirmed in Plato
  whatever the chat's mode, except under the kill switch or before go-live.
  Before this, most taps landed in paused chats and got silence and no
  Plato update, and patients tapped two or three times (3 Dec 2026).
- **The post-visit thank-you asks first.** scripts/reminders' Google
  review ask calls `/internal/review-ask` (`phase: "check"`) before each
  send: never past the kill switch or go-live, never to a chat a person has
  (`human`, `waiting`) or paused on purpose (`policy.review_ask_blocked`);
  Chris's ordinary pause is fine. After the send (`phase: "sent"`) it goes
  into the history, nothing else changes (owner, 4 Dec 2026).
- **A home visit never gets the clinic's address.** Every customer message
  about a home visit leaves out Lentor Modern and directions: the
  confirmation template is picked on goji-booking's `home` flag, and with no
  home template set the WhatsApp confirmation is skipped, not sent as the
  clinic one (owner, 27 Nov 2026).
- **Staff numbers are never customers.** `WA_AGENT_STAFF` messages go to
  `handle_staff` before any lookup, model call or metric; the numbers live in
  a private env file, never the repo. Pings name customers by first name or
  last 4 digits only.
