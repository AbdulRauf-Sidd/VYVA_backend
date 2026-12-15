"""
Engagement funnels. Runs hourly, one function per flow (see docs/engagement_funnels_plan.md).

The admin "Engagement Status" page (services/engagement_status.py) mirrors these rules.
Every flow follows the same shape: find users who qualify, check the shared gate (opt-in, waking hours,
snooze, daily cap), then send a WhatsApp template or queue a call. What was done is recorded in
engagement_outreach, which is also how a step is prevented from firing twice in the same episode.
"""
import random
from datetime import datetime, timedelta, timezone
from typing import List, Optional

from sqlalchemy import desc, func, select
from sqlalchemy.orm import selectinload

from celery_app import celery_app
from core.config import settings
from core.database import SessionLocal
from core.logging import get_logger
from models.brain_coach import BrainCoachResponses
from models.engagement import EngagementOutreach
from models.medication import MedicationLog, MedicationStatus
from models.organization import TemplateTypeEnum, TwilioWhatsappTemplates
from models.user import User
from models.user_check_ins import CheckInType, ScheduledSession, UserCheckin
from models.whatsapp_messages import WhatsappMessage
from services import engagement as eng
from services.meta_whatsapp_service import send_meta_template_by_type

logger = get_logger(__name__)

MISSED_CALL_STATUSES = ("no_answer", "failed")  # a declined call is the user's choice, not a miss


class Run:
    """One pass over all flows. With dry_run nothing is sent or written; actions are only collected."""

    def __init__(self, db, now: datetime, dry_run: bool):
        self.db, self.now, self.dry_run = db, now, dry_run
        self.actions: List[str] = []
        self.delays: dict = {}  # user id -> when their delayed messages will be retried
        self.capped: set = set()  # dry run only: users who would have used today's message

    # ----- gate -----
    def can_contact(self, user: User, flow: str, cap: bool = True) -> bool:
        if not eng.in_waking_hours(user.timezone, self.now):
            return False
        if eng.is_snoozed(self.db, user.id, flow, self.now):
            return False
        if cap and (user.id in self.capped or eng.cap_used(self.db, user.id, user.timezone, self.now)):
            return False
        return True

    def done(self, user: User, flow: str, step: str, since: datetime) -> bool:
        return any(r.step == step for r in eng.flow_rows(self.db, user.id, flow, since))

    # ----- actions -----
    def send_template(self, user: User, flow: str, step: str, template_type: str, variables: dict,
                      anchor: datetime, cap: bool = True, actions: tuple = ()) -> bool:
        # Not on top of a reminder, session or call: try again 30-45 minutes later, when the flows
        # run afresh for this user, so the message only goes if its condition still holds.
        if eng.has_clash(self.db, user, self.now):
            self.delay(user, flow)
            return False
        if self.dry_run:
            if cap:
                self.capped.add(user.id)
            self.actions.append(f"user {user.id}: {flow}/{step} -> WhatsApp {template_type}")
            return True
        row = EngagementOutreach(user_id=user.id, flow=flow, step=step, channel="whatsapp",
                                 status="pending", anchor=anchor, counts_toward_cap=cap)
        self.db.add(row)
        self.db.flush()
        try:
            send_meta_template_by_type(
                self.db, template_type=template_type, to_phone=user.phone_number,
                language=user.preferred_consultation_language, organization_id=user.organization_id,
                payload=variables,
                # one per quick-reply button, in the template's button order
                button_payloads=[f"{eng.BUTTON_PREFIX}{flow}:{a}:{row.id}" for a in actions] or None,
            )
            row.status = "sent"
        except ValueError as e:
            # No template configured yet: leave no trace, so it fires once the template exists.
            logger.warning(f"Engagement {flow}/{step} for user {user.id} skipped: {e}")
            self.db.delete(row)
        except Exception as e:
            logger.error(f"Engagement {flow}/{step} for user {user.id} failed: {e}")
            row.status = "failed"
            row.error = str(e)[:500]
        self.db.commit()
        return True

    def delay(self, user: User, flow: str):
        if self.dry_run:
            self.actions.append(f"user {user.id}: {flow} -> delayed 30-45 min (something else is due around now)")
            return
        until = self.delays.get(user.id)
        if until is None:
            seconds = random.randint(30 * 60, 45 * 60)
            until = self.delays[user.id] = self.now + timedelta(seconds=seconds)
            run_engagement_flows.apply_async(kwargs={"user_ids": [user.id]}, countdown=seconds + 5)
        # holds the flow back from the hourly run until then
        self.db.add(EngagementOutreach(user_id=user.id, flow=flow, step="delayed", channel="none", status="sent",
                                       snooze_until=until, counts_toward_cap=False))
        self.db.commit()

    def place_call(self, user: User, flow: str, step: str, first_message: str, anchor: datetime, cap: bool = True):
        """Escalation: a main-agent call. Off unless ENGAGEMENT_ESCALATION_ENABLED."""
        if not settings.ENGAGEMENT_ESCALATION_ENABLED:
            if self.dry_run:
                self.actions.append(f"user {user.id}: {flow}/{step} -> call (escalation is OFF, skipped)")
            return
        if self.dry_run:
            self.actions.append(f"user {user.id}: {flow}/{step} -> call")
            return
        if eng.queue_call(self.db, user, flow, self.now, first_message):
            self.db.add(EngagementOutreach(user_id=user.id, flow=flow, step=step, channel="call",
                                           status="sent", anchor=anchor, counts_toward_cap=cap))
            self.db.commit()


# ---------- flow 1: general engagement ----------

GENERAL_BUTTONS = ("call_now", "remind")


def pending_reminder(db, user_id: int, engaged_at: Optional[datetime], now: datetime):
    """The general nudge the user asked to be reminded about, unless they have said something since."""
    rows = eng.flow_rows(db, user_id, "general", now - timedelta(days=19))
    nudge = next((r for r in reversed(rows) if r.step == "nudge"), None)
    if not nudge or nudge.outcome != "remind" or not nudge.snooze_until:
        return None
    if any(r.step == "reminder" and r.sent_at > nudge.sent_at for r in rows):
        return None
    tapped = nudge.snooze_until - eng.REMIND_AFTER
    # the tap itself is the latest thing we heard from them (allow for clock differences)
    if engaged_at and engaged_at > tapped + timedelta(minutes=5):
        return None
    return nudge


def flow_general(run: Run, users, engaged):
    for u in users:
        if (run.now - u.created_at).days < 14:
            continue  # new users are handled by the new-user flow
        name = u.first_name or ""
        asked = pending_reminder(run.db, u.id, engaged.get(u.id), run.now)
        if asked:
            if run.can_contact(u, "general"):  # the one-day snooze has to be over
                run.send_template(u, "general", "reminder", TemplateTypeEnum.engagement_nudge.value, {1: name},
                                  asked.anchor, actions=GENERAL_BUTTONS)
            continue
        anchor = engaged.get(u.id) or u.created_at
        quiet_days = (run.now - anchor).days
        if quiet_days < 3 or not run.can_contact(u, "general"):
            continue
        if not run.done(u, "general", "nudge", anchor) and not run.done(u, "general", "reminder", anchor):
            run.send_template(u, "general", "nudge", TemplateTypeEnum.engagement_nudge.value, {1: name}, anchor,
                              actions=GENERAL_BUTTONS)
        elif quiet_days >= 7 and not run.done(u, "general", "call", anchor):
            run.place_call(u, "general", "call", eng.text("first_general", u.preferred_consultation_language, name=name), anchor)


# ---------- flow 5: new user, first week ----------

def flow_new_user(run: Run, users, engaged):
    for u in users:
        age = run.now - u.created_at
        if age < timedelta(days=2) or age > timedelta(days=14):
            continue
        last = engaged.get(u.id)
        if last and last > u.created_at:
            continue  # already had a conversation
        if not run.can_contact(u, "new_user"):
            continue
        name = u.first_name or ""
        if not run.done(u, "new_user", "welcome", u.created_at):
            run.send_template(u, "new_user", "welcome", TemplateTypeEnum.engagement_welcome.value, {1: name}, u.created_at,
                              actions=("call_now",))
        elif age >= timedelta(days=5) and not run.done(u, "new_user", "call", u.created_at):
            run.place_call(u, "new_user", "call", eng.text("first_new_user", u.preferred_consultation_language, name=name), u.created_at)


# ---------- flow 2: brain coach ----------

def _got_weekly_brain_report(db, user: User, now: datetime) -> bool:
    """The Monday 'no activity' report may already have nudged them about the brain coach."""
    names = db.execute(
        select(TwilioWhatsappTemplates.template_id).where(
            TwilioWhatsappTemplates.template_type.in_([
                TemplateTypeEnum.brain_coach_weekly_no_activity.value,
                TemplateTypeEnum.brain_coach_weekly_summary.value,
            ])
        )
    ).scalars().all()
    if not names:
        return False
    digits = "".join(c for c in (user.phone_number or "") if c.isdigit())
    return db.execute(
        select(WhatsappMessage.id).where(
            WhatsappMessage.phone_number == digits,
            WhatsappMessage.direction == "out",
            WhatsappMessage.template_name.in_(names),
            WhatsappMessage.created_at > now - timedelta(days=3),
        ).limit(1)
    ).first() is not None


def flow_brain_coach(run: Run, users, engaged):
    checkins = {
        c.user_id: c for c in run.db.execute(
            select(UserCheckin).where(UserCheckin.check_in_type == CheckInType.brain_coach.value, UserCheckin.is_active.is_(True))
        ).scalars().all()
    }
    last_session = dict(run.db.execute(
        select(BrainCoachResponses.user_id, func.max(BrainCoachResponses.created)).group_by(BrainCoachResponses.user_id)
    ).all())

    for u in users:
        checkin = checkins.get(u.id)
        if not checkin:
            continue
        anchor = last_session.get(u.id) or checkin.created_at
        if (run.now - anchor).days < eng.BRAIN_COACH_QUIET_DAYS:
            continue
        # A finished track (nudge, reminder, pause) stays closed until the pause is over.
        rows = eng.flow_rows(run.db, u.id, "brain_coach", max(anchor, run.now - timedelta(days=eng.BRAIN_COACH_TRACK_DAYS)))
        steps = {r.step: r for r in rows}
        if "pause" in steps:
            continue
        if "nudge" not in steps:
            if run.can_contact(u, "brain_coach") and not _got_weekly_brain_report(run.db, u, run.now):
                run.send_template(u, "brain_coach", "nudge", TemplateTypeEnum.engagement_brain_coach.value,
                                  {1: u.first_name or ""}, anchor, actions=("start", "remind"))
            continue
        nudge = steps["nudge"]
        if nudge.outcome == "remind" and "reminder" not in steps:
            if run.can_contact(u, "brain_coach"):  # the one-day snooze has to be over
                run.send_template(u, "brain_coach", "reminder", TemplateTypeEnum.engagement_brain_coach.value,
                                  {1: u.first_name or ""}, anchor, actions=("start", "remind"))
            continue
        last = steps.get("reminder") or nudge
        if run.now - last.sent_at >= timedelta(days=5) and not run.dry_run:
            run.db.add(EngagementOutreach(user_id=u.id, flow="brain_coach", step="pause", channel="none", status="sent",
                                          anchor=anchor, snooze_until=run.now + timedelta(days=14), counts_toward_cap=False))
            run.db.commit()


# ---------- flow 3: medication ----------

def _med_batches(db, user_id: int, now: datetime):
    """Reminder moments (grouped by minute), newest first, as (minute, all_unconfirmed)."""
    minute = func.date_trunc("minute", MedicationLog.created_at)
    return db.execute(
        select(minute.label("m"), func.bool_and(MedicationLog.status == MedicationStatus.unconfirmed.value))
        .where(
            MedicationLog.user_id == user_id,
            MedicationLog.created_at < now - timedelta(hours=2),  # grace period to reply
            MedicationLog.created_at > now - timedelta(days=14),
        )
        .group_by("m").order_by(desc("m")).limit(eng.MEDICATION_UNCONFIRMED_BEFORE_CARETAKER + 4)
    ).all()


def flow_medication(run: Run, users, engaged):
    with_unconfirmed = set(run.db.execute(
        select(MedicationLog.user_id).where(
            MedicationLog.status == MedicationStatus.unconfirmed.value,
            MedicationLog.created_at > run.now - timedelta(days=14),
        ).distinct()
    ).scalars().all())

    for u in users:
        if u.id not in with_unconfirmed:
            continue
        streak = []
        for minute, all_unconfirmed in _med_batches(run.db, u.id, run.now):
            if not all_unconfirmed:
                break
            streak.append(minute)
        if len(streak) < eng.MEDICATION_UNCONFIRMED_BEFORE_MESSAGE:
            continue
        if run.db.execute(
            select(MedicationLog.id).where(
                MedicationLog.user_id == u.id, MedicationLog.status == MedicationStatus.taken.value,
                MedicationLog.created_at > streak[0],
            ).limit(1)
        ).first():
            continue  # confirmed a newer reminder, still inside the grace period
        anchor = streak[-1]  # start of the streak, so a growing streak does not fire again
        if not run.done(u, "medication", "check", anchor):
            if run.can_contact(u, "medication", cap=False):
                run.send_template(u, "medication", "check", TemplateTypeEnum.engagement_medication.value,
                                  {1: u.first_name or ""}, anchor, cap=False,
                                  actions=("all_good", "change_times"))
        elif len(streak) >= eng.MEDICATION_UNCONFIRMED_BEFORE_CARETAKER and not run.done(u, "medication", "caretaker", anchor):
            # Escalation: tell the caretaker (consent required). Off unless ENGAGEMENT_ESCALATION_ENABLED.
            if not settings.ENGAGEMENT_ESCALATION_ENABLED:
                if run.dry_run:
                    run.actions.append(f"user {u.id}: medication/caretaker -> caretaker message (escalation is OFF, skipped)")
                continue
            if run.dry_run:
                run.actions.append(f"user {u.id}: medication/caretaker -> caretaker message")
                continue
            if eng.alert_caretaker(run.db, u, TemplateTypeEnum.engagement_caretaker_alert.value,
                                   {1: u.caretaker.name if u.caretaker else "", 2: u.first_name or "", 3: str(len(streak))},
                                   require_consent=True):
                run.db.add(EngagementOutreach(user_id=u.id, flow="medication", step="caretaker", channel="caretaker",
                                              status="sent", anchor=anchor, counts_toward_cap=False))
                run.db.commit()


# ---------- flow 4: check-in misses ----------

def flow_checkin_missed(run: Run, users, engaged):
    by_user = {u.id: u for u in users}
    checkins = run.db.execute(
        select(UserCheckin).where(
            UserCheckin.check_in_type == CheckInType.check_up_call.value,
            UserCheckin.is_active.is_(True),
            UserCheckin.user_id.in_(list(by_user)),
        )
    ).scalars().all()

    for checkin in checkins:
        u = by_user[checkin.user_id]
        sessions = run.db.execute(
            select(ScheduledSession).where(
                ScheduledSession.user_checkin_id == checkin.id,
                ScheduledSession.session_type == CheckInType.check_up_call.value,
                ScheduledSession.is_completed.is_(True),
            ).order_by(desc(ScheduledSession.scheduled_at)).limit(10)
        ).scalars().all()

        missed_run = []
        for s in sessions:
            if s.status not in MISSED_CALL_STATUSES:
                break
            missed_run.append(s)
        # Check-in calls are tried once a day now, so "two misses" means two days in a row.
        if len(missed_run) < 2 or (run.now - missed_run[0].scheduled_at) > timedelta(hours=36):
            continue
        if (engaged.get(u.id) or missed_run[0].scheduled_at) > missed_run[0].scheduled_at:
            continue  # they have been in touch since the last miss
        anchor = missed_run[-1].scheduled_at  # start of the run, so one message per run of misses
        nudge = next((r for r in eng.flow_rows(run.db, u.id, "checkin", anchor) if r.step == "nudge"), None)

        if nudge is None:
            if run.can_contact(u, "checkin"):
                run.send_template(u, "checkin", "nudge", TemplateTypeEnum.engagement_checkin_missed.value,
                                  {1: u.first_name or ""}, anchor)
        elif missed_run[0].scheduled_at > nudge.sent_at and not run.done(u, "checkin", "escalate", anchor):
            # Another miss after we messaged them: hand over to the emergency flow.
            # ESCALATION IS COMMENTED OUT FOR NOW. Uncomment to enable.
            logger.info(f"Check-in escalation for user {u.id} would trigger here (disabled).")
            if run.dry_run:
                run.actions.append(f"user {u.id}: checkin/escalate -> emergency flow (commented out, skipped)")
            # if not run.dry_run:
            #     from tasks.management_tasks import _escalate_missed_checkins
            #     _escalate_missed_checkins(run.db, u.id)
            #     run.db.add(EngagementOutreach(user_id=u.id, flow="checkin", step="escalate", channel="caretaker",
            #                                   status="sent", anchor=anchor, counts_toward_cap=False))
            #     run.db.commit()


# Order is priority: all but medication share one message per user per day.
FLOWS = (flow_medication, flow_checkin_missed, flow_new_user, flow_brain_coach, flow_general)


def run_flows(dry_run: bool = False, user_ids: Optional[List[int]] = None) -> List[str]:
    """Run every flow once. Returns what was (or, with dry_run, would be) done."""
    if not settings.WHATSAPP_INITIATION_ENABLED and not dry_run:
        logger.info("Engagement flows skipped: WHATSAPP_INITIATION_ENABLED is false")
        return []
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        stmt = select(User).where(
            User.engagement_outreach.is_(True),
            User.is_active.is_(True),
            User.phone_number.isnot(None),
            User.timezone.isnot(None),
            User.organization_id.isnot(None),
        ).options(selectinload(User.caretaker))
        if user_ids:
            stmt = stmt.where(User.id.in_(user_ids))
        users = db.execute(stmt).scalars().all()
        run = Run(db, now, dry_run)
        if not users:
            return run.actions
        engaged = eng.last_engaged_map(db, [u.id for u in users])
        for flow in FLOWS:
            try:
                flow(run, users, engaged)
            except Exception as e:
                db.rollback()
                logger.error(f"Engagement flow {flow.__name__} failed: {e}", exc_info=True)
        return run.actions


@celery_app.task(name="run_engagement_flows")
def run_engagement_flows(user_ids: Optional[List[int]] = None):
    run_flows(user_ids=user_ids)
