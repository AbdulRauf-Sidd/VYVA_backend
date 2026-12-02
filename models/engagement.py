from sqlalchemy import Column, Integer, String, Text, DateTime, ForeignKey, Boolean, Index
from sqlalchemy.sql import func

from core.database import Base


class EngagementOutreach(Base):
    """One proactive contact (or pause) made by an engagement funnel. Also holds snoozes and the daily cap."""

    __tablename__ = "engagement_outreach"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    flow = Column(String(30), nullable=False)  # general | brain_coach | medication | checkin | new_user
    step = Column(String(30), nullable=False)  # nudge | call | reminder | check | caretaker | pause ...
    channel = Column(String(20), nullable=False)  # whatsapp | call | caretaker | none
    status = Column(String(20), nullable=False, default="sent")  # pending | sent | failed
    outcome = Column(String(30), nullable=True)  # the button the user tapped
    anchor = Column(DateTime(timezone=True), nullable=True)  # what the step is measured from (last engagement etc.)
    snooze_until = Column(DateTime(timezone=True), nullable=True)
    counts_toward_cap = Column(Boolean, nullable=False, default=True)
    error = Column(Text, nullable=True)
    sent_at = Column(DateTime(timezone=True), server_default=func.now(), index=True)

    __table_args__ = (Index("ix_engagement_outreach_user_flow_step", "user_id", "flow", "step"),)
