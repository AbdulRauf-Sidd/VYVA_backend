"""
Where each opted-in user stands in the engagement funnels, and what would happen next. Read only.

The rules here mirror the flows in tasks/engagement_tasks.py: change one, change the other.
Dates assume the user does nothing; a reply, an answered call or a finished session resets them.
"""
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select

from core.config import settings
from models.brain_coach import BrainCoachResponses
from models.organization import TemplateTypeEnum
from models.user import User
from models.user_check_ins import CheckInType, ScheduledSession, UserCheckin
from scripts.utils import get_zoneinfo_safe
from services import engagement as eng
from services.meta_whatsapp_service import find_template
from tasks import engagement_tasks as flows

CALLS_OFF = "calls are turned off"
CARETAKER_OFF = "caretaker alerts are turned off"
PAUSED = "WhatsApp is paused"


def _aware(value):
    return value if value is None or value.tzinfo else value.replace(tzinfo=timezone.utc)


class _Status:
    def __init__(self, db, now: datetime):
        self.db, self.now, self.rows = db, now, []
        self.taken: set = set()  # (user id, local date) already used by the one-a-day limit

    def local(self, user, value) -> str:
        return _aware(value).astimezone(get_zoneinfo_safe(user.timezone)).strftime("%d %b %H:%M")

    def history(self, user, flow, since):
        return {r.step: r for r in eng.flow_rows(self.db, user.id, flow, since)}

    def sent(self, user, row) -> str:
        verb = "failed" if row.status == "failed" else "sent"
        return f"{row.step} {verb} {self.local(user, row.sent_at)}"

    def add(self, user, flow, stage, next_step, due=None, template=None, blocked=None, cap=True):
        """due: when the next step's condition is met; None if it depends on something that has not happened."""
        held = [blocked] if blocked else []
        if template:
            if not settings.WHATSAPP_INITIATION_ENABLED:
                held.append(PAUSED)
            if not find_template(self.db, template.value, user.preferred_consultation_language, user.organization_id):
                held.append(f"no {template.value} template for {user.preferred_consultation_language or 'english'}")
        expected, expected_at = "–", None
        if due is not None:
            expected_at = max(_aware(due), self.now)
            snoozed = self.db.execute(
                select(func.max(flows.EngagementOutreach.snooze_until)).where(
                    flows.EngagementOutreach.user_id == user.id, flows.EngagementOutreach.flow == flow)
            ).scalar()
            if snoozed and _aware(snoozed) > expected_at:
                expected_at = _aware(snoozed)
                held.append(f"snoozed until {self.local(user, snoozed)}")
            if cap and expected_at <= self.now and eng.cap_used(self.db, user.id, user.timezone, self.now):
                expected_at = eng.tomorrow_morning_utc(user.timezone, self.now)
                held.append("already contacted today")
            expected_at = eng.clamp_to_waking(expected_at, user.timezone)
            if cap and template and not blocked:
                zone = get_zoneinfo_safe(user.timezone)
                while (user.id, expected_at.astimezone(zone).date()) in self.taken:
                    expected_at = eng.tomorrow_morning_utc(user.timezone, expected_at)
                    if "one message a day" not in held:
                        held.append("one message a day")
                self.taken.add((user.id, expected_at.astimezone(zone).date()))
            expected = "next hourly run" if expected_at <= self.now else self.local(user, expected_at)
        self.rows.append({"user_id": user.id, "name": user.full_name, "flow": flow, "stage": stage,
                          "next": next_step, "expected": expected, "held": ", ".join(held),
                          "sort": expected_at or datetime.max.replace(tzinfo=timezone.utc)})

    # ----- one method per flow -----
    def general(self, user, engaged):
        created = _aware(user.created_at)
        if (self.now - created).days < 14:
            return
        anchor = _aware(engaged.get(user.id)) or created
        done = self.history(user, "general", anchor)
        asked = flows.pending_reminder(self.db, user.id, _aware(engaged.get(user.id)), self.now)
        if asked:
            self.add(user, "general", "asked to be reminded", "reminder", self.now, TemplateTypeEnum.engagement_nudge)
        elif "nudge" not in done and "reminder" not in done:
            self.add(user, "general", f"quiet since {self.local(user, anchor)}", "nudge after 3 quiet days",
                     anchor + timedelta(days=3), TemplateTypeEnum.engagement_nudge)
        elif "call" not in done:
            self.add(user, "general", self.sent(user, done.get("reminder") or done["nudge"]), "call after 7 quiet days",
                     anchor + timedelta(days=7), blocked=None if settings.ENGAGEMENT_ESCALATION_ENABLED else CALLS_OFF)
        else:
            self.add(user, "general", self.sent(user, done["call"]), "nothing until the user engages again")

    def new_user(self, user, engaged):
        created = _aware(user.created_at)
        if self.now - created > timedelta(days=14):
            return
        last = _aware(engaged.get(user.id))
        if last and last > created:
            return self.add(user, "new_user", "had a conversation", "finished")
        done = self.history(user, "new_user", created)
        if "welcome" not in done:
            self.add(user, "new_user", f"joined {self.local(user, created)}", "welcome on day 2",
                     created + timedelta(days=2), TemplateTypeEnum.engagement_welcome)
        elif "call" not in done:
            self.add(user, "new_user", self.sent(user, done["welcome"]), "call on day 5",
                     created + timedelta(days=5), blocked=None if settings.ENGAGEMENT_ESCALATION_ENABLED else CALLS_OFF)
        else:
            self.add(user, "new_user", self.sent(user, done["call"]), "finished")

    def brain_coach(self, user, checkin, last_session):
        if not checkin:
            return
        anchor = _aware(last_session or checkin.created_at)
        done = self.history(user, "brain_coach", max(anchor, self.now - timedelta(days=eng.BRAIN_COACH_TRACK_DAYS)))
        quiet = f"no session since {self.local(user, anchor)}"
        template = TemplateTypeEnum.engagement_brain_coach
        if "pause" in done:
            until = done["pause"].snooze_until
            self.add(user, "brain_coach", "paused", "starts over after the pause",
                     _aware(until) if until else None, template)
        elif "nudge" not in done:
            blocked = ("got the weekly brain coach report in the last 3 days"
                       if flows._got_weekly_brain_report(self.db, user, self.now) else None)
            self.add(user, "brain_coach", quiet, f"nudge after {eng.BRAIN_COACH_QUIET_DAYS} days without a session",
                     anchor + timedelta(days=eng.BRAIN_COACH_QUIET_DAYS), template, blocked)
        elif done["nudge"].outcome == "remind" and "reminder" not in done:
            self.add(user, "brain_coach", self.sent(user, done["nudge"]), "reminder", self.now, template)
        else:
            last = done.get("reminder") or done["nudge"]
            self.add(user, "brain_coach", self.sent(user, last), "14 day pause",
                     _aware(last.sent_at) + timedelta(days=5), cap=False)

    def medication(self, user):
        streak = []
        for minute, all_unconfirmed in flows._med_batches(self.db, user.id, self.now):
            if not all_unconfirmed:
                break
            streak.append(minute)
        if not streak:
            return
        count = f"{len(streak)} unconfirmed reminder(s) in a row"
        done = self.history(user, "medication", _aware(streak[-1]))
        if "check" not in done:
            enough = len(streak) >= eng.MEDICATION_UNCONFIRMED_BEFORE_MESSAGE
            self.add(user, "medication", count, f"message after {eng.MEDICATION_UNCONFIRMED_BEFORE_MESSAGE} in a row", self.now if enough else None,
                     TemplateTypeEnum.engagement_medication, cap=False)
        elif "caretaker" not in done:
            self.add(user, "medication", f"{count}, {self.sent(user, done['check'])}", f"caretaker alert after {eng.MEDICATION_UNCONFIRMED_BEFORE_CARETAKER} in a row",
                     self.now if len(streak) >= eng.MEDICATION_UNCONFIRMED_BEFORE_CARETAKER else None, cap=False,
                     blocked=None if settings.ENGAGEMENT_ESCALATION_ENABLED else CARETAKER_OFF)
        else:
            self.add(user, "medication", self.sent(user, done["caretaker"]), "nothing until a reminder is confirmed")

    def checkin_missed(self, user, checkin, engaged):
        if not checkin:
            return
        sessions = self.db.execute(
            select(ScheduledSession).where(
                ScheduledSession.user_checkin_id == checkin.id,
                ScheduledSession.session_type == CheckInType.check_up_call.value,
                ScheduledSession.is_completed.is_(True),
            ).order_by(ScheduledSession.scheduled_at.desc()).limit(10)
        ).scalars().all()
        missed = []
        for session in sessions:
            if session.status not in flows.MISSED_CALL_STATUSES:
                break
            missed.append(session)
        rule = "message after 2 missed days in a row"
        if not missed or self.now - _aware(missed[0].scheduled_at) > timedelta(hours=36):
            return self.add(user, "checkin", "no recent misses", rule)
        last = _aware(engaged.get(user.id))
        if last and last > _aware(missed[0].scheduled_at):
            return self.add(user, "checkin", "in touch since the last miss", rule)
        count = f"{len(missed)} missed check-in(s) in a row"
        nudge = self.history(user, "checkin", _aware(missed[-1].scheduled_at)).get("nudge")
        if nudge:
            self.add(user, "checkin", f"{count}, {self.sent(user, nudge)}", "emergency flow after another miss",
                     blocked="this step is disabled")
        else:
            self.add(user, "checkin", count, rule, self.now if len(missed) >= 2 else None,
                     TemplateTypeEnum.engagement_checkin_missed)


def engagement_status(db, now: datetime | None = None) -> list[dict]:
    """One row per opted-in user and flow that applies to them, soonest first. Sync session."""
    status = _Status(db, now or datetime.now(timezone.utc))
    users = db.execute(select(User).where(User.engagement_outreach.is_(True)).order_by(User.id)).scalars().all()

    eligible = []
    for user in users:
        missing = [label for label, ok in (
            ("account is inactive", user.is_active), ("no phone number", user.phone_number),
            ("no timezone", user.timezone), ("no organization", user.organization_id)) if not ok]
        if missing:
            status.rows.append({"user_id": user.id, "name": user.full_name, "flow": "all", "stage": "not contacted",
                                "next": "–", "expected": "–", "held": ", ".join(missing),
                                "sort": datetime.max.replace(tzinfo=timezone.utc)})
        else:
            eligible.append(user)
    if eligible:
        ids = [u.id for u in eligible]
        engaged = eng.last_engaged_map(db, ids)
        checkins = {
            (c.user_id, c.check_in_type): c for c in db.execute(
                select(UserCheckin).where(UserCheckin.user_id.in_(ids), UserCheckin.is_active.is_(True))
            ).scalars().all()
        }
        sessions = dict(db.execute(
            select(BrainCoachResponses.user_id, func.max(BrainCoachResponses.created))
            .where(BrainCoachResponses.user_id.in_(ids)).group_by(BrainCoachResponses.user_id)
        ).all())
        for user in eligible:
            # same order as FLOWS: it decides who gets the day's one message
            status.medication(user)
            status.checkin_missed(user, checkins.get((user.id, CheckInType.check_up_call.value)), engaged)
            status.new_user(user, engaged)
            status.brain_coach(user, checkins.get((user.id, CheckInType.brain_coach.value)), sessions.get(user.id))
            status.general(user, engaged)
    return sorted(status.rows, key=lambda r: (r["sort"], r["user_id"]))
