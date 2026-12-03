"""One rule for recording a user's answer to a check-in, shared by every reply channel."""

from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from models.user_check_ins import CheckinLog, CheckinLogStatusEnum

# An answer belongs to the latest log only if that log is this recent; otherwise it gets its own row.
RESPONSE_WINDOW = timedelta(hours=12)


def latest_log_stmt(checkin_id: int):
    return select(CheckinLog).where(CheckinLog.checkin_id == checkin_id).order_by(CheckinLog.date.desc()).limit(1)


def record_response(db, latest: CheckinLog | None, *, user_id: int, checkin_id: int, status: str, overwrite: bool = True):
    """
    Apply an answer given the check-in's latest log (from latest_log_stmt). Works with sync and
    async sessions; the caller commits. With overwrite=False a recent answer is left as it is.
    """
    now = datetime.now(timezone.utc)
    if latest and latest.date and now - latest.date < RESPONSE_WINDOW:
        if overwrite or latest.status == CheckinLogStatusEnum.unconfirmed.value:
            latest.status = status
        return
    db.add(CheckinLog(user_id=user_id, checkin_id=checkin_id, status=status, date=now))
