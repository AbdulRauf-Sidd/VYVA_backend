from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, JSON, String, Text
from sqlalchemy.sql import func

from core.database import Base


class AiAgentMessage(Base):
    """The model's transcript per user: what it was told, the tools it called and what it answered.
    What actually went over WhatsApp is in whatsapp_messages; wa_message_id links the two."""

    __tablename__ = "ai_agent_messages"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    run_id = Column(String(36), nullable=True, index=True)  # one run = one reply to the user
    role = Column(String(12), nullable=False)  # user | assistant | tool
    content = Column(JSON, nullable=False)  # the chat message as sent to the model
    wa_message_id = Column(String(255), nullable=True, index=True)  # Meta's id of the WhatsApp message it stands for
    tool_name = Column(String(60), nullable=True)  # tool rows only
    status = Column(String(12), nullable=True)  # tool rows only: ok | error
    error = Column(Text, nullable=True)
    duration_ms = Column(Integer, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, index=True)


class AiAgentState(Base):
    __tablename__ = "ai_agent_state"

    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    last_message_id = Column(Integer, nullable=False, default=0)  # last whatsapp_messages.id handled
    paused = Column(Boolean, nullable=False, default=False)  # True: the agent leaves this user alone
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class AiAgentPendingAction(Base):
    """A change the model proposed, waiting for the user's yes."""

    __tablename__ = "ai_agent_pending_actions"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    tool = Column(String(60), nullable=False)
    args = Column(JSON, nullable=False)
    summary = Column(Text, nullable=False)
    after_message_id = Column(Integer, nullable=False)  # a newer message from the user is needed to confirm
    status = Column(String(12), nullable=False, default="pending")  # pending | done | cancelled | expired | failed
    result = Column(JSON, nullable=True)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
