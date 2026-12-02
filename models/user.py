"""
User model for authentication and user management.
"""

from datetime import datetime
from sqlalchemy import false as sa_false
from sqlalchemy import Column, Integer, String, Boolean, DateTime, Text, ForeignKey, Enum as SQLEnum
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from enum import Enum as PyEnum
from models.organization import Organization
from models.elevenlabs_agents import ElevenLabsAgents
from core.database import Base


class PreferredConsultationLanguageEnum(str, PyEnum):
    english = "english"
    spanish = "spanish"
    german = "german"
    french = "french"

class PreferredReportsChannelEnum(str, PyEnum):
    whatsapp = "whatsapp"
    email = "email"
    

class BrainCoachComplexityEnum(str, PyEnum):
    easy = "Easy"
    medium = "Medium"
    advanced = "Advanced"
    progressive = "Progressive"

#-------------------------------------------------------

class User(Base):
    """User model for authentication and user management."""
    
    __tablename__ = "users"
    
    #Main
    id = Column(Integer, primary_key=True, index=True)
    first_name = Column(String(100), nullable=True)
    last_name = Column(String(100), nullable=True)
    email = Column(String(255), index=True, nullable=True, unique=False)
    phone_number = Column(String(20), nullable=False, unique=True)
    # land_line = Column(String(20), nullable=True)
    is_primary_landline = Column(Boolean, nullable=True, default=False)
    age = Column(Integer, nullable=True)
    admin_profile = relationship("AdminUser", back_populates="user", uselist=False, cascade="all, delete-orphan", passive_deletes=True)
    timezone=Column(String(30), nullable=True)
    date_of_birth = Column(DateTime, nullable=True)
    organization = relationship("Organization", back_populates="users")
    organization_id = Column(Integer, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=True)
    preferred_consultation_language = Column(String(30), nullable=True)
    preferred_communication_channel = Column(String(50), nullable=True)
    onboarding_user_id = Column(Integer, ForeignKey("onboarding_users.id", ondelete="CASCADE"), nullable=True, unique=True)
    onboarding_user = relationship("OnboardingUser", backref="user", uselist=False)
    secondary_phone = Column(String(20), nullable=True, unique=True)

    #Health and Care
    health_conditions = Column(Text, nullable=True)
    mobility = Column(String(255), nullable=True)


    #Social Companion
    password_hash = Column(String(255), nullable=True)
    local_event_recommendations = Column(Boolean, nullable=True)

    #sessions
    user_checkins = relationship("UserCheckin", back_populates="user", cascade="all, delete-orphan", passive_deletes=True)

    checkin_logs = relationship(
        "CheckinLog",
        back_populates="user",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )

    #Medications
    medications = relationship("Medication", back_populates="user", cascade="all, delete-orphan", passive_deletes=True)
    wants_caretaker_alerts = Column(Boolean, nullable=True, default = True)
    wants_reminders = Column(Boolean, nullable=True, default=True)
    # Opt-in for proactive engagement messages/calls (funnels). Off until enabled per user.
    engagement_outreach = Column(Boolean, nullable=False, default=False, server_default=sa_false())
    preferred_reminder_channel = Column(String(50), nullable=True)
    medication_logs = relationship(
        "MedicationLog",
        back_populates="user",
        cascade="all, delete-orphan", passive_deletes=True
    )
    # escalate_to_emergency_contact = Column(Boolean, nullable=True)
    symptom_checker_responses = relationship("SymptomCheckerResponse", back_populates="user", cascade="all, delete-orphan", passive_deletes=True)
    brain_responses = relationship("BrainCoachResponses", back_populates="user", cascade="all, delete-orphan", passive_deletes=True)

    #Reminders
    preferred_reports_channel = Column(String(20), default='whatsapp', nullable=True)

    emergency_call_to_caretaker = Column(Boolean, nullable=True, default=True)
    emergency_call_to_government_services = Column(Boolean, nullable=True, default=True)
    emergency_protocol_status = Column(Boolean, nullable=True, default=True)  
    emergency_protocol_after_3_missed_checkins = Column(Boolean, nullable=True, default=True)

    
    #Care taker
    caretaker_id = Column(Integer, ForeignKey("caretakers.id", ondelete="CASCADE"), nullable=True, index=True)
    caretaker = relationship("Caretaker", back_populates="assigned_users")

    doctor = relationship("Doctor", back_populates="user", uselist=False)
    caretaker_consent = Column(Boolean, nullable=True) 

    #First Time agents
    medication_manager_first_time = Column(Boolean, nullable=True, default=True)
    social_companion_first_time = Column(Boolean, nullable=True, default=True)
    brain_coach_first_time = Column(Boolean, nullable=True, default=True)
    symptom_checker_first_time = Column(Boolean, nullable=True, default=True)
    assisstant_first_time = Column(Boolean, nullable=True, default=True)
    
    #Auth
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())
    last_login = Column(DateTime(timezone=True), nullable=True)
    # hashed_password = Column(String(255), nullable=False)

    # Address fields
    street = Column(String(255), nullable=True)
    city = Column(String(100), nullable=True)  
    postal_code = Column(String(20), nullable=True)  
    country = Column(String(100), nullable=True)
    address = Column(Text, nullable=True)
    house_number = Column(String(40), nullable=True)
    latitude = Column(String(50), nullable=True)
    longitude = Column(String(50), nullable=True)

    # #Brain Coach
    # brain_coach_complexity = Column(String(50), nullable=True)  
    
    # #Nutrition Services
    # nutrition_services_activation = Column(Boolean, nullable=True)

    # #Concierge Services
    # concierge_services_activation = Column(Boolean, nullable=True)

    # #Scam Protection
    # scam_protection_activation = Column(Boolean, nullable=True)


    #Fall Detection
    fall_detection_activation = Column(Boolean, nullable=True, default=True)
    fall_auto_alert_to_caregiver = Column(Boolean, nullable=True, default=True) 
    

    #Device Notifications
    device_token = Column(String(150), nullable=True)
    expiration = Column(String(50), nullable=True)
    p256dh = Column(String(100), nullable=True)
    auth = Column(String(100), nullable=True)


    def __repr__(self):
        return f"id: {self.id}, Name: {self.full_name}"
    
    @property
    def full_name(self) -> str:
        """Get user's full name."""
        if self.first_name and self.last_name:
            return f"{self.first_name} {self.last_name}"
        elif self.first_name:
            return self.first_name
        elif self.last_name:
            return self.last_name
        return self.email 
    
    @property
    def full_address(self) -> str:
        """Return the user's full address as a readable string."""
        parts = [
            self.postal_code,
            self.street,
            self.city,
            self.country
        ]
        parts = [p.strip() for p in parts if p and p.strip()]
        if parts:
            return ", ".join(parts)
        return self.address.strip() if self.address and self.address.strip() else "Not Available"

    

class AdminUser(Base):
    __tablename__ = "admin_users"
    
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), unique=True, nullable=False)
    username = Column(String(100), unique=True, nullable=False)
    password_hash = Column(String(255), nullable=False)
    is_superadmin = Column(Boolean, default=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    user = relationship("User", back_populates="admin_profile", uselist=False)
    
    def __repr__(self):
        return f"<AdminUser(id={self.id}, username='{self.username}')>"
    


class Caretaker(Base):
    __tablename__ = "caretakers"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), nullable=False)
    email = Column(String(255), unique=True, nullable=True)
    phone_number = Column(String(20), nullable=True, unique=True)
    is_active = Column(Boolean, default=True)
    language = Column(String(30), default='english', server_default="english")
    # username = Column(String(100), unique=True, nullable=False)
    # password_hash = Column(String(255), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())
    assigned_users = relationship("User", back_populates="caretaker")


    wants_medication_alerts = Column(Boolean, default = True)
    preferred_notification_channel = Column(String(50), default='whatsapp', server_default="whatsapp") 
    wants_fall_alerts = Column(Boolean, default=False)

    device_token = Column(String(150), nullable=True)
    expiration = Column(String(50), nullable=True)
    p256dh = Column(String(100), nullable=True)
    auth = Column(String(100), nullable=True)

    @property
    def full_name(self) -> str:
        """Get user's full name."""
        return self.name 
    

    def __repr__(self):
        # Use getattr with default to avoid triggering lazy loads
        obj_id = getattr(self, 'id', 'detached')
        name = getattr(self, 'name', 'unknown')
        return f"<Caretaker(id={obj_id}, name='{name}')>"