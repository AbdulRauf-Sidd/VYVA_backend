"""
Fill the sentiment and direction columns of eleven_labs_sessions from the stored analysis JSON.

  python -m scripts.backfill_session_fields            # rows still missing sentiment or direction
  python -m scripts.backfill_session_fields --dry-run  # count what would change, write nothing
  python -m scripts.backfill_session_fields --all      # re-read every row and overwrite

Safe to re-run. Rows with no sentiment data are left untouched.
"""
import argparse

from sqlalchemy import or_, select

from core.database import SessionLocal
from models.eleven_labs_sessions import ElevenLabsSessions
from services.session_fields import extract_session_fields

BATCH = 500


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--all", action="store_true", help="include rows that are already filled")
    args = parser.parse_args()

    scanned = updated = 0
    last_id = 0
    with SessionLocal() as db:
        while True:
            stmt = select(ElevenLabsSessions).where(ElevenLabsSessions.id > last_id).order_by(ElevenLabsSessions.id).limit(BATCH)
            if not args.all:
                stmt = stmt.where(or_(ElevenLabsSessions.sentiment_label.is_(None), ElevenLabsSessions.direction.is_(None)))
            rows = db.execute(stmt).scalars().all()
            if not rows:
                break
            for row in rows:
                scanned += 1
                values = extract_session_fields(row.analysis, row.call_metadata, row.payload)
                if values:
                    updated += 1
                    if not args.dry_run:
                        for column, value in values.items():
                            setattr(row, column, value)
            last_id = rows[-1].id
            if not args.dry_run:
                db.commit()
            db.expire_all()
            print(f"scanned {scanned}, with data {updated}")

    print(f"Done{' (dry run)' if args.dry_run else ''}: {updated} of {scanned} rows have data.")


if __name__ == "__main__":
    main()
