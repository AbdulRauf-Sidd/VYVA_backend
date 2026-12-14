"""
Turn engagement outreach on for all active Zamora users. Dry run unless --apply is given.

    python -m scripts.enable_zamora_engagement           # only lists who would change
    python -m scripts.enable_zamora_engagement --apply   # makes the change
"""
import sys

from sqlalchemy import select

from core.database import get_sync_session
from models.organization import Organization
from models.user import User

ORGANIZATION_NAME = "Zamora"


def main(apply: bool):
    with get_sync_session() as db:
        organization = db.execute(
            select(Organization).where(Organization.name == ORGANIZATION_NAME)
        ).scalars().first()
        if not organization:
            print(f"No organization named {ORGANIZATION_NAME}")
            return
        users = db.execute(
            select(User).where(
                User.organization_id == organization.id,
                User.is_active.is_(True),
                User.engagement_outreach.isnot(True),
            )
            .order_by(User.id)
        ).scalars().all()
        for user in users:
            print(f"  {user.id}  {user.full_name}" + ("" if user.timezone else "  (no timezone: will not be contacted)"))
        print(f"{len(users)} user(s) have engagement off.")

        if not apply:
            print("Dry run, nothing changed. Run again with --apply.")
            return
        if not users:
            return
        for user in users:
            user.engagement_outreach = True
        db.commit()
        # needed to undo exactly this change
        print(f"Turned on for ids: {','.join(str(u.id) for u in users)}")


if __name__ == "__main__":
    main("--apply" in sys.argv[1:])
