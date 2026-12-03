from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from models.user_check_ins import CheckinLog, CheckinLogStatusEnum


def record_checkin_response(db: Session, user_id: int, checkin_id: int, status: str, overwrite: bool = True):
    """
    Record a user's answer to a check-in. The latest log is updated if it is less than 12 hours old,
    otherwise a new one is added. With overwrite=False an already answered log is left as it is.
    The caller commits. From an async session: await db.run_sync(record_checkin_response, ...)
    """
    log = db.execute(
        select(CheckinLog).where(CheckinLog.checkin_id == checkin_id).order_by(CheckinLog.date.desc()).limit(1)
    ).scalars().first()
    now = datetime.now(timezone.utc)

    if log and log.date and now - log.date < timedelta(hours=12):
        if overwrite or log.status == CheckinLogStatusEnum.unconfirmed.value:
            log.status = status
    else:
        db.add(CheckinLog(user_id=user_id, checkin_id=checkin_id, status=status, date=now))
