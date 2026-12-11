from datetime import date, datetime, time, timedelta
from sqlalchemy import Column, Integer, String, DateTime, Boolean, ForeignKey, Enum as SQLEnum
from sqlalchemy.sql import func
from zoneinfo import ZoneInfo
from sqlalchemy.orm import relationship
from sqlalchemy import event
from slugify import slugify
from enum import Enum as PyEnum


from core.database import Base

class Organization(Base):
    __tablename__ = "organizations"
    
    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), nullable=False)
    country = Column(String(50), nullable=False)
    name_slug = Column(String(100), nullable=True, unique=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    onboarding_agent_id = Column(String(100), nullable=False)
    users = relationship("User", cascade="all, delete-orphan", passive_deletes=True, back_populates="organization")
    onboarding_users = relationship("OnboardingUser", cascade="all, delete-orphan", passive_deletes=True, back_populates="organization")
    sub_domain = Column(String(100), nullable=True, unique=True)
    is_active = Column(Boolean, default=True)
    phone_number_id = Column(String(50), nullable=True)

    agents = relationship(
        "OrganizationAgents",
        back_populates="organization",
        cascade="all, delete-orphan",
        passive_deletes=True
    )
    emergency_numbers = relationship(
        "EmergencyNumber",
        back_populates="organization",
        cascade="all, delete-orphan",
        passive_deletes=True
    )
    doctors = relationship(
        "Doctor",
        back_populates="organization",
        cascade="all, delete-orphan",
        passive_deletes=True
    )

    def __repr__(self):
        return f"<Organization(id={self.id}, name='{self.name}')>"  

class AgentTypeEnum(str, PyEnum):
    medication_manager = "medication_manager"
    main_agent = "main_agent"
    symptom_checker = "symptom_checker"
    brain_coach = "brain_coach"
    onboarding_agent = "onboarding_agent"
    medication_reminder = "medication_reminder"
    fall_detector = "fall_detector"
    emergency_responder = "emergency_responder"
    check_in = "check_in"
    general_reminder = "general_reminder"

class OrganizationAgents(Base):
    __tablename__ = "organization_agents"
    
    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), nullable=False)
    agent_id = Column(String(255), nullable=False)
    agent_type = Column(String(30), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    organization_id = Column(Integer, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    organization = relationship("Organization", back_populates="agents")
    name_slug = Column(String(100), nullable=False)
    is_active = Column(Boolean, default=True)
    
    def __repr__(self):
        return f"<OrganizationAgents(id={self.id}, name='{self.name}')>"
    

@event.listens_for(OrganizationAgents, "before_insert")
def before_insert(mapper, connection, target):
    if target.name and not target.name_slug:
        target.name_slug = slugify(target.name)


class TemplateTypeEnum(str, PyEnum):
    medication_reminder = "medication_reminder"
    magic_link = "magic_link"
    caretaker_magic_link = "caretaker_magic_link"
    symptom_checker = "symptom_checker"
    fall_detection = "fall_detection"
    brain_coach = "brain_coach"
    brain_coach_caretaker = "brain_coach_caretaker"
    brain_coach_weekly_summary = "brain_coach_weekly_summary"
    brain_coach_weekly_no_activity = "brain_coach_weekly_no_activity"
    ask_for_reminder = "ask_for_reminder"
    emergency_contact_alert = "emergency_contact_alert"
    otp = "otp"
    places_results = "places_results"
    checkin_whatsapp = "checkin_whatsapp"
    brain_coach_invite = "brain_coach_invite"
    engagement_nudge = "engagement_nudge"
    engagement_brain_coach = "engagement_brain_coach"
    engagement_medication = "engagement_medication"
    engagement_checkin_missed = "engagement_checkin_missed"
    engagement_welcome = "engagement_welcome"
    engagement_caretaker_help = "engagement_caretaker_help"
    engagement_caretaker_alert = "engagement_caretaker_alert"
    emergency_transfer_alert = "emergency_transfer_alert"  # template_type is String(30)
    brain_coach_report_user = "brain_coach_report_user"  # {1} user name, {2} caregiver login link
    brain_coach_report_caretaker = "brain_coach_report_caretaker"  # {1} caregiver, {2} user, {3} link
    # WhatsApp call permission requests, sent by ElevenLabs
    general_permission = "general_permission"
    checkin_permission = "checkin_permission"  # not used yet
    brain_coach_permission = "brain_coach_permission"  # not used yet

class TwilioWhatsappTemplates(Base):
    __tablename__ = "twilio_whatsapp_templates"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), nullable=False)
    language = Column(String(30), nullable=False)
    template_type = Column(String(30), nullable=False)
    template_id = Column(String(100), nullable=False)
    meta_language = Column(String(15), nullable=True)  # exact code in Meta (es_ES); empty = derived from language
    organization_id = Column(Integer, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=True)
    is_active = Column(Boolean, default=True)


    def __repr__(self):
        return f"<TwilioWhatsappTemplates(id={self.id}, name='{self.name}')>"