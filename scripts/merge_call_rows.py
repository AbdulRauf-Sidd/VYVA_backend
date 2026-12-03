"""
Merge the old two-rows-per-call data in eleven_labs_sessions into one row per call.

    python -m scripts.merge_call_rows           # report only
    python -m scripts.merge_call_rows --apply   # write (deletes the merged duplicate rows)

Safe to re-run.
"""

import sys
from collections import defaultdict

from sqlalchemy import select

from core.database import SessionLocal
from models.eleven_labs_sessions import ElevenLabsSessions as Session
from services.call_records import FINAL_STATUSES, PENDING_STATUSES
from services.elevenlabs_service import call_status_from_webhook

BATCH = 500


def _status_from_payload(row):
    data = (row.payload or {}).get("data")
    return call_status_from_webhook(row.event_type, data, None) if isinstance(data, dict) else row.status


def merge(apply: bool = False):
    counts = defaultdict(int)
    with SessionLocal() as db:
        # Dial-time rows that never got a conversation_id, grouped by the call they belong to
        trackers = defaultdict(list)
        for row_id, call_sid in db.execute(
            select(Session.id, Session.call_sid)
            .where(Session.conversation_id.is_(None), Session.call_sid.isnot(None))
            .order_by(Session.id)
        ):
            trackers[call_sid].append(row_id)

        for done, (call_sid, ids) in enumerate(trackers.items(), 1):
            rows = [db.get(Session, row_id) for row_id in ids]
            target = db.execute(select(Session).where(Session.conversation_id == call_sid)).scalars().first()
            if target:
                counts["merged into webhook row"] += 1
            else:
                target = rows.pop(0)
                target.conversation_id = call_sid
                counts["no webhook row, id filled in"] += 1

            for row in rows:
                for column in ("user_id", "agent_id", "agent_type", "phone_number"):
                    setattr(target, column, getattr(target, column) or getattr(row, column))
                if row.status in FINAL_STATUSES:
                    target.status = row.status
                if row.created and (not target.created or row.created < target.created):
                    target.created = row.created
                db.delete(row)
                counts["duplicate rows removed"] += 1

            target.call_sid = call_sid
            target.direction = target.direction or "outbound"
            db.flush()
            if apply and done % BATCH == 0:
                db.commit()

        # Webhook rows still holding ElevenLabs' conversation status ("done", ...) instead of the call outcome
        last_id = 0
        while True:
            rows = db.execute(
                select(Session)
                .where(
                    Session.id > last_id,
                    Session.conversation_id.isnot(None),
                    Session.payload.isnot(None),
                    Session.status.is_(None) | Session.status.notin_(FINAL_STATUSES + PENDING_STATUSES),
                )
                .order_by(Session.id)
                .limit(BATCH)
            ).scalars().all()
            if not rows:
                break
            for row in rows:
                last_id = row.id
                row.status = _status_from_payload(row)
                row.call_sid = row.conversation_id
                counts["status converted"] += 1
            db.flush()
            if apply:
                db.commit()

        if apply:
            db.commit()
        else:
            db.rollback()

    print("applied" if apply else "dry run, nothing written")
    for name, count in counts.items():
        print(f"  {name}: {count}")


if __name__ == "__main__":
    merge(apply="--apply" in sys.argv)
