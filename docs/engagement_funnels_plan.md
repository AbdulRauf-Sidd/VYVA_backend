# Engagement funnels: plan

Status: **built, untested against live data.** Escalation steps (funnel calls, caretaker messages) are off behind `ENGAGEMENT_ESCALATION_ENABLED`; flow 4's emergency hand-over is commented out in `tasks/engagement_tasks.py`. Code: `services/engagement.py`, `tasks/engagement_tasks.py`, `models/engagement.py`. Dry run: `test_engagement_flows([user_id])` in `scripts/tests.py`.

### Deploy
1. `alembic upgrade head`; restart API, Celery worker and **beat** (new hourly task at minute 30).
2. Create and get approved (Meta, per language), as rows in the templates table with the Meta template **name**: `engagement_nudge` (1 var, buttons: Call me now / Later today / Not today), `engagement_welcome` (1 var; Call me now / Tomorrow morning / Not now), `engagement_brain_coach` (1 var; Start today / Remind me tomorrow), `engagement_medication` (1 var; All good / Change my times / I need help), `engagement_checkin_missed` (1 var; Call me now / I'm fine, thanks), `engagement_caretaker_help` (2 vars: caretaker name, user name), `engagement_caretaker_alert` (3 vars: caretaker name, user first name, count). Button order must match.
3. Opt users in: set `engagement_outreach` true per user (admin user form). Default is off.
4. Dry run first. A missing template is skipped with a warning, not an error.
5. Settings (`.env`): `ENGAGEMENT_ESCALATION_ENABLED` (false), `ENGAGEMENT_MIN_CALL_SECONDS` (20), `ENGAGEMENT_WAKING_START` / `_END` (9 / 20, user local).

Original plan follows. Goal: re-engage users who go quiet, using WhatsApp nudges first and calls second.

## Decisions so far
- **Engaged** = an answered call with some length (a duration threshold, e.g. 20s) **or** an incoming WhatsApp message. Inbound calls count.
- **Daily cap**: 1 proactive contact per user per local day. Medication and check-in-miss flows are exempt (safety), with their own cooldowns.
- **Opt-out**: a new user flag, `engagement_outreach`. Nothing in the funnels touches a user with it off. Decide the default for existing users (suggest off until checked).
- **Rules live in code**, not an admin screen, for now.
- **Sentiment is not used in funnels.** It is stored in its own columns on `eleven_labs_sessions` for reporting only.
- Start WhatsApp-only; add calls once the numbers look sensible.

## Data we have
| Need | Source |
|---|---|
| Finished conversations (duration, summary, direction, sentiment) | `eleven_labs_sessions`, webhook rows (`conversation_id` set). Onboarding calls are saved too, with `user_id` NULL unless the phone matches a user |
| Call status while ringing | `eleven_labs_sessions`, tracker rows (`call_sid` = ElevenLabs conversation id) |
| WhatsApp in/out and delivery status | `whatsapp_messages` |
| Check-up calls | `user_checkins`, `checkin_log_status`, `scheduled_sessions` |
| Brain coach activity | `brain_coach_responses` |
| Medication doses | `medication_logs` (taken / missed / unconfirmed / upcoming) |
| Manual calls and messages | `manual_calls`, `manual_whatsapp` |

## How it works
- **Celery beat** hourly task `run_engagement_flows` calls one function per flow.
- Each flow is **one SQL query** that returns candidate users.
- A new table **`engagement_outreach`** records what was sent: `user_id`, `flow`, `step`, `channel`, `sent_at`, `snooze_until`, `outcome`, `episode_started_at`. It holds snoozes, "once per episode", pauses and the cap, and is the log for measuring results. Unique on (user, flow, step, episode).
- An **episode** starts when a user goes quiet and ends at their next engagement.
- **Shared gate**, in order: opt-in flag; agent/template exists for the org; user's local waking hours; daily cap; not snoozed; step not already sent this episode.
- **Actions**: WhatsApp via `send_meta_template_by_type` with quick-reply payloads; calls via a `manual_calls` row (add a `source` column to tell funnel calls from manual ones).
- **Buttons**: funnel payloads use their own prefix, `eng:<flow>:<action>:<outreach_id>`, routed before the medication parser (which expects `Action:ids:template_type` and converts ids to ints). Free-text replies are stored already and count as engagement.

## Detecting "engaged"
```sql
-- calls
SELECT user_id, max(created) FROM eleven_labs_sessions
WHERE user_id IS NOT NULL AND duration >= 20 GROUP BY user_id;
-- WhatsApp replies
SELECT user_id, max(created_at) FROM whatsapp_messages
WHERE direction = 'in' AND user_id IS NOT NULL GROUP BY user_id;
```
Last engaged = the later of the two. A user with neither: count from `users.created_at`. `whatsapp_messages.user_id` is set only when the number matches `users.phone_number` as `+digits`.

Note: a "Not today" tap is itself a reply, so it resets the clock; store the snooze explicitly anyway.

## Flows

### 1. General engagement
- **Detect**: last engaged 3+ days ago.
- **Message**: "Hi {{1}}, it's Vyva. We haven't chatted in a few days and I'd love to hear how you are. Would you like me to give you a call?"
- **Buttons**: Call me now / Later today / Not today.
- **Handling**: *Call me now* → main-agent call row for now. *Later today* → call row about 4h later, moved into waking hours. *Not today* → snooze 3 days. 7 days quiet → main-agent call, first message "Hi {{1}}, it's Vyva. I wanted to check in, how have you been?" (once per episode). Counts toward the cap.

### 2. Brain coach
- **Detect**: latest `brain_coach_responses.created` older than 5 days, for users with an active brain coach check-in. Skip anyone who got the Monday `brain_coach_weekly_no_activity` message that week.
- **Message**: reuse `brain_coach_weekly_no_activity` if the wording fits; otherwise "Hi {{1}}, your brain coach sessions are waiting for you. Even five minutes of puzzles and memory games helps keep your mind sharp. Ready for today's?"
- **Buttons**: Start today / Remind me tomorrow.
- **Handling**: *Start today* → brain coach call. This must go through `initiate_brain_coach_session` (it builds a conversation plan and expects a pending `ScheduledSession`), not a plain main-agent call. *Remind me tomorrow* → snooze 1 day, once per episode. No response after 5 more days → pause the track 14 days. Tone: benefit, never guilt.

### 3. Medication streak
- **Detect**: the user's last 2 `medication_logs` are both unconfirmed, past a grace period of a couple of hours.
- **Message**: "Hi {{1}}, I noticed your last couple of medication reminders weren't confirmed. Is everything okay? Reply here if you need help or want me to change your reminder times."
- **Buttons**: All good / Change my times / I need help.
- **Handling**: *I need help* → alert the caretaker now and tell the user (free-text reply is allowed, they just replied). *Change my times* → main-agent call about adjusting reminders. 4 unconfirmed doses with no response → WhatsApp to the caretaker, only if `caretaker_consent`.
- **Notes**: never imply the dose was not taken. Exempt from the cap. An existing missed-dose caretaker alert reuses the `medication_reminder` template and is likely rejected; give this its own template and make sure the two do not both fire.

### 4. Check-in misses
- **Detect**: event hook in `update_scheduled_call_status`, not a query, when a session reaches 2 failed attempts.
- **Message**: "Hi {{1}}, I tried to reach you for your daily check-in but couldn't get through. Whenever you're free, I'm here. Would you like me to try again?"
- **Buttons**: Call me now / I'm fine, thanks.
- **Handling**: *I'm fine* → mark the `CheckinLog` reported and complete the session (retries already stop once the log is not "unconfirmed"). *Call me now* → queue `initiate_check_up_call`. No response → the existing 3-miss emergency flow takes over.
- **Open decision**: today the 2 misses are 2 attempts within minutes (retries are 60s apart), so the user has only a few minutes to reply. Either delay the emergency escalation 15-30 min after the WhatsApp, or define it as 2 missed days in a row. The first message goes to the user, not the caretaker, to avoid false alarms.

### 5. New-user first week
- **Detect**: `users.created_at` 2+ days ago and no engagement since creation. Decide whether the onboarding call counts as a conversation (suggest: no).
- **Day 2 message**: "Welcome to Vyva, {{1}}! You're all set up. The easiest way to start is a short chat with me. Shall I call you now?"
- **Buttons**: Call me now / Tomorrow morning / Not now.
- **Handling**: *Call me now* → main-agent call. *Tomorrow morning* → call row about 9am local next day. *Not now* → snooze 1 day.
- **Day 5**: main-agent call, first message "Hi {{1}}, I'm Vyva, I wanted to say hello and show you what I can help you with."

## Later ideas (not in v1)
- Weekly recap to users: "{{2}} chats, {{3}} brain coach sessions, {{4}} medication reminders taken". Send only to users with some activity; use a gentler template for a quiet week.
- Caretaker digest and quiet alert (7 days without engagement), both needing `caretaker_consent`. Meta may class the quiet alert as Utility.
- Learn each user's best answering time and call then.
- Choose channel from history: WhatsApp for people who never answer calls, calls for people who ignore WhatsApp.
- Different action for a declined call (back off) versus a missed one (try another time).

## Wording rules
Short and warm, with the name. One question per message. Always an easy way out ("Not today"). Spanish first; translate for meaning, not literally. Avoid "missed" and "failed" in anything addressed to the user. Buttons may become free text depending on how the ElevenLabs WhatsApp integration goes.

## Templates and Meta
Each flow needs new `TemplateTypeEnum` values, rows in `twilio_whatsapp_templates` (with the Meta template **name**), and Meta approval per language. Nudges and recaps are usually **Marketing** category (higher cost, expects user opt-in). Funnel calls with a custom first message need the ElevenLabs override setting enabled on the agent.

## Check before building
1. `SELECT status, count(*) FROM medication_logs GROUP BY 1;`: what an unanswered reminder is stored as (flow 3 depends on it), and which column holds the scheduled time.
2. Are outbound calls duplicated in `eleven_labs_sessions` (tracker row + webhook row)? The engagement query uses webhook rows only, so it is safe either way.
3. `SELECT agent_type, direction, count(*), count(user_id) FROM eleven_labs_sessions GROUP BY 1, 2;`: confirm onboarding rows and inbound calls appear.
4. Is `users.phone_number` consistently `+digits`? The WhatsApp reply match and the engagement query depend on it.
5. Which users get the brain coach flow (assumed: those with an active brain coach check-in).

## Build order
1. "Days since engaged" per user in the admin user list (shows today's dormant count before anything is sent).
2. `engagement_outreach` table, the shared gate, flow 1 and the log.
3. Flows 5 and 2 (same shape as flow 1).
4. Flow 4, after the timing decision.
5. Flow 3 last: it touches health data and the caretaker flow.
6. Measure each flow as "engaged within N days after it fired" and drop what does not work.
