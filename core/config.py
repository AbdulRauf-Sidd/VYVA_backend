"""
Configuration settings for Vyva Backend.

Uses Pydantic Settings for environment variable management.
"""

import os
from typing import List, Optional
from pydantic import Field
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """Application settings."""
    
    # Environment
    ENV: str = Field(default="development", env="ENV")
    DEBUG: bool = Field(default=False, env="DEBUG")
    LOG_LEVEL: str = Field(default="INFO", env="LOG_LEVEL")
    
    # Logging Control
    ENABLE_FILE_LOGGING: bool = Field(default=True, env="ENABLE_FILE_LOGGING")
    ENABLE_REQUEST_LOGGING: bool = Field(default=True, env="ENABLE_REQUEST_LOGGING")
    
    # Application
    APP_NAME: str = Field(default="Vyva Backend", env="APP_NAME")
    VERSION: str = Field(default="1.0.0", env="VERSION")
    
    # Server
    HOST: str = Field(default="0.0.0.0", env="HOST")
    PORT: int = Field(default=8000, env="PORT")

    REDIS_URL: str = Field(default="redis://localhost:6379/0", env="REDIS_URL")
    CELERY_BROKER_URL: str = REDIS_URL
    CELERY_RESULT_BACKEND: str = REDIS_URL

    origins: List[str] = [
        "http://localhost:8080",  # frontend URL
        "https://onboarding.vyva.io",
        "http://localhost:3000",
        "https://zamora.vyva.io",
        "https://care-zamora.vyva.io",
        "https://rcadmin.vyva.life",
    ]
    
    # CORS
    # ALLOWED_HOSTS: List[str] = Field(
    #     default=["*"],
    #     env="ALLOWED_HOSTS"
    # )

    DATABASE_URL: Optional[str] = Field(default=None, env="DATABASE_URL")
    PRODUCTION_DATABASE_URL: Optional[str] = Field(default=None, env="PRODUCTION_DATABASE_URL")

    OTP_TTL_MINUTES: int = 10
    MAX_ATTEMPTS: int = 5

    SESSION_DURATION: int = 60 * 24 * 365 # 365 days
    SESSION_COOKIE_NAME: str = "session_id"

    FRONTEND_URL: str = Field(default="vyva.io", env="FRONTEND_URL")


    @property
    def database_url(self) -> str:
        if self.ENV == "development":
            return self.DATABASE_URL or ""
        return self.PRODUCTION_DATABASE_URL or ""    
    
        
    DATABASE_POOL_SIZE: int = Field(default=10, env="DATABASE_POOL_SIZE")
    DATABASE_MAX_OVERFLOW: int = Field(default=20, env="DATABASE_MAX_OVERFLOW")
    
    # Security
    SECRET_KEY: str = Field(
        default="secret-key",
        env="SECRET_KEY"
    )
    ALGORITHM: str = Field(default="HS256", env="ALGORITHM")
    ACCESS_TOKEN_EXPIRE_MINUTES: int = Field(
        default=15,
        env="ACCESS_TOKEN_EXPIRE_MINUTES"
    )
    REFRESH_TOKEN_EXPIRE_DAYS: int = Field(
        default=180,
        env="REFRESH_TOKEN_EXPIRE_DAYS"
    )
    
    # Email Configuration
    SMTP_HOST: Optional[str] = Field(default=None, env="SMTP_HOST")
    SMTP_PORT: int = Field(default=587, env="SMTP_PORT")
    SMTP_USER: Optional[str] = Field(default=None, env="SMTP_USER")
    SMTP_PASSWORD: Optional[str] = Field(default=None, env="SMTP_PASSWORD")
    SMTP_TLS: bool = Field(default=True, env="SMTP_TLS")
    SMTP_SSL: bool = Field(default=False, env="SMTP_SSL")

    MAILGUN_API_URL: Optional[str] = Field(default=None, env="MAILGUN_API_URL")

    MAILGUN_API_KEY: Optional[str] = Field(default=None, env="MAILGUN_API_KEY")
    
    # SMS Configuration (Twilio)
    TWILIO_ACCOUNT_SID: str = Field(default=None, env="TWILIO_ACCOUNT_SID")
    TWILIO_AUTH_TOKEN: str = Field(default=None, env="TWILIO_AUTH_TOKEN")
    TWILIO_PHONE_NUMBER: str = Field(default=None, env="TWILIO_PHONE_NUMBER")
    
    # SMS Configuration (Zamarda)
    ZAMARDA_API_KEY: Optional[str] = Field(default=None, env="ZAMARDA_API_KEY")
    ZAMARDA_API_SECRET: Optional[str] = Field(default=None, env="ZAMARDA_API_SECRET")

    # WhatsApp Configuration (Meta Cloud API)
    META_WHATSAPP_ACCESS_TOKEN: Optional[str] = Field(default=None, env="META_WHATSAPP_ACCESS_TOKEN")
    META_WHATSAPP_PHONE_NUMBER_ID: Optional[str] = Field(default=None, env="META_WHATSAPP_PHONE_NUMBER_ID")
    META_WHATSAPP_API_VERSION: str = Field(default="v21.0", env="META_WHATSAPP_API_VERSION")
    # WhatsApp Business Account ID (not the phone number ID), used to list templates in the admin
    META_WHATSAPP_BUSINESS_ACCOUNT_ID: Optional[str] = Field(default=None, env="META_WHATSAPP_BUSINESS_ACCOUNT_ID")
    # Webhook: the token you enter in the Meta dashboard, and the app secret used to verify X-Hub-Signature-256
    META_WEBHOOK_VERIFY_TOKEN: Optional[str] = Field(default=None, env="META_WEBHOOK_VERIFY_TOKEN")
    META_APP_SECRET: Optional[str] = Field(default=None, env="META_APP_SECRET")
    # True if the OTP template is a Meta "authentication" template (it has a copy-code button that needs the code too)
    # Engagement funnels
    ENGAGEMENT_ESCALATION_ENABLED: bool = Field(default=False, env="ENGAGEMENT_ESCALATION_ENABLED")  # funnel calls and caretaker steps
    ENGAGEMENT_MIN_CALL_SECONDS: int = Field(default=20, env="ENGAGEMENT_MIN_CALL_SECONDS")  # an answered call counts as engaged above this
    ENGAGEMENT_WAKING_START: int = Field(default=9, env="ENGAGEMENT_WAKING_START")  # local hours in which we contact users
    ENGAGEMENT_WAKING_END: int = Field(default=20, env="ENGAGEMENT_WAKING_END")
    # Retry unanswered check-up calls and escalate after 3 misses. Off for now.
    # true lets a caregiver log in with only a phone number (no OTP)
    CARETAKER_PHONE_LOGIN_ENABLED: bool = Field(default=False, env="CARETAKER_PHONE_LOGIN_ENABLED")
    # false pauses the WhatsApp messages Vyva starts: check-ins, brain coach invites and engagement funnels
    WHATSAPP_INITIATION_ENABLED: bool = Field(default=True, env="WHATSAPP_INITIATION_ENABLED")
    CHECKIN_RETRIES_ENABLED: bool = Field(default=False, env="CHECKIN_RETRIES_ENABLED")
    # Header key (X-API-Key) for POST /api/v1/caretaker-alerts/transfer. The endpoint is closed while unset.
    CARETAKER_ALERT_API_KEY: Optional[str] = Field(default=None, env="CARETAKER_ALERT_API_KEY")
    META_WHATSAPP_OTP_HAS_COPY_BUTTON: bool = Field(default=False, env="META_WHATSAPP_OTP_HAS_COPY_BUTTON")

    # WhatsApp Configuration (Twilio)
    TWILIO_WHATSAPP_FROM_NUMBER: str = Field(default=None, env="TWILIO_WHATSAPP_FROM_NUMBER")
    TWILIO_WHATSAPP_TEMPLATE_SID: str = Field(default=None, env="TWILIO_WHATSAPP_TEMPLATE_SID")
    TWILIO_WHATSAPP_REMINDER_TEMPLATE_SID: str = Field(default=None, env="TWILIO_WHATSAPP_REMINDER_TEMPLATE_SID")
    TWILIO_WHATSAPP_BRAIN_COACH_TEMPLATE_SID: str = Field(default=None, env="TWILIO_WHATSAPP_BRAIN_COACH_TEMPLATE_SID")
    TWILIO_WHATSAPP_ONBOARDING_TEMPLATE_SID: str = Field(default=None, env="TWILIO_WHATSAPP_ONBOARDING_TEMPLATE_SID")
    TWILIO_WHATSAPP_CARETAKER_ONBOARDING_TEMPLATE_SID: str = Field(default=None, env="TWILIO_WHATSAPP_CARETAKER_ONBOARDING_TEMPLATE_SID")
    TWILIO_WHATSAPP_OTP_TEMPLATE_SID: str = Field(default=None, env="TWILIO_WHATSAPP_OTP_TEMPLATE_SID")

    
    # ElevenLabs TTS
    ELEVENLABS_API_KEY: Optional[str] = Field(default=None, env="ELEVENLABS_API_KEY")
    ELEVENLABS_BASE_URL: str = Field(
        default="https://api.elevenlabs.io",
        env="ELEVENLABS_BASE_URL"
    )
    ELEVENLABS_HEADER_KEY: Optional[str] = Field(
        default="xi-api-key",
        env="ELEVENLABS_HEADER_KEY"
    )
    ELEVENLABS_MEDICATION_AGENT_ID: Optional[str] = Field(
        default=None,
        env="ELEVENLABS_MEDICATION_AGENT_ID"
    )
    ELEVENLABS_AGENT_PHONE_NUMBER_ID: Optional[str] = Field(
        default=None,
        env="ELEVENLABS_AGENT_PHONE_NUMBER"
    )
    ELEVENLABS_FALL_DETECTION_AGENT_ID: Optional[str] = Field(
        default=None,
        env="ELEVENLABS_FALL_DETECTION_AGENT_ID"
    )

    ELEVENLABS_EMERGENCY_AGENT_ID: Optional[str] = Field(
        default=None,
        env="ELEVENLABS_EMERGENCY_AGENT_ID"
    )

    ELEVENLABS_SYMPTOM_CHECKER_AGENT_ID: Optional[str] = Field(
        default=None,
        env="ELEVENLABS_SYMPTOM_CHECKER_AGENT_ID"
    )

    ELEVENLABS_OUTBOUND_CALL_URL: str = "https://api.elevenlabs.io/v1/convai/sip-trunk/outbound-call"

    OPENAI_MODEL: Optional[str] = Field(
        default=None,
        env="OPENAI_MODEL"
    )

    OPENAI_MAX_TOKENS: Optional[int] = Field(
        default=None,
        env="OPENAI_MAX_TOKENS"
    )

    OPENAI_TEMPERATURE: Optional[float] = Field(
        default=None,
        env="OPENAI_TEMPERATURE"
    )

    OPENAI_API_KEY: Optional[str] = Field(
        default=None,
        env="OPENAI_API_KEY"
    )

    OPENAI_WORKFLOW_ID: Optional[str] = Field(
        default=None,
        env="OPENAI_WORKFLOW_ID"
    )

    # AI agent answering WhatsApp messages
    AI_AGENT_ENABLED: bool = Field(default=False, env="AI_AGENT_ENABLED")
    AI_AGENT_MODEL: str = Field(default="gpt-6-luna", env="AI_AGENT_MODEL")
    AI_AGENT_TRANSCRIPTION_MODEL: str = Field(default="gpt-4o-transcribe", env="AI_AGENT_TRANSCRIPTION_MODEL")
    AI_AGENT_REASONING_EFFORT: str = "none"  # gpt-6-luna only allows function tools on chat completions with "none"
    AI_AGENT_MAX_TOKENS: int = Field(default=2000, env="AI_AGENT_MAX_TOKENS")
    AI_AGENT_MAX_ROUNDS: int = Field(default=6, env="AI_AGENT_MAX_ROUNDS")  # model calls per reply
    AI_AGENT_DEBOUNCE_SECONDS: float = Field(default=3.0, env="AI_AGENT_DEBOUNCE_SECONDS")  # wait for a burst of messages
    AI_AGENT_RUNS_PER_HOUR: int = Field(default=30, env="AI_AGENT_RUNS_PER_HOUR")  # replies per user
    AI_AGENT_HISTORY_HOURS: int = Field(default=24, env="AI_AGENT_HISTORY_HOURS")

    SERP_API_KEY: Optional[str] = Field(
        default=None,
        env="SERP_API_KEY"
    )
    
    SERP_BASE_URL: Optional[str] = Field(default=None, env='SERP_BASE_URL')
    
    # Sentry (Optional)
    SENTRY_DSN: Optional[str] = Field(default=None, env="SENTRY_DSN")
    SENTRY_ENVIRONMENT: str = Field(default="development", env="SENTRY_ENVIRONMENT")
    
    # Redis (Optional, for caching)
    REDIS_URL: Optional[str] = Field(default=None, env="REDIS_URL")

    # Google Places (v1)
    GOOGLE_PLACES_API_KEY: Optional[str] = Field(default=None, env="GOOGLE_PLACES_API_KEY")
    GOOGLE_PLACES_BASE_URL: str = Field(default="https://places.googleapis.com/v1", env="GOOGLE_PLACES_BASE_URL")

    GOOGLE_MAPS_API_KEY: str = Field(env="GOOGLE_MAPS_API_KEY")

    MEM0_API_KEY: Optional[str] = Field(default=None, env="MEM0_API_KEY")

    ADMIN_USERNAME: str = Field(default="", env="ADMIN_USERNAME")
    ADMIN_PASSWORD: str = Field(default="", env="ADMIN_PASSWORD")

    MEDIASTACK_ACCESS_KEY: str = Field(default="", env="MEDIASTACK_ACCESS_KEY")
    
    SEARXNG_URL: str = Field(default='http://localhost:8099/search', env="SEARXNG_URL")

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"
        case_sensitive = True
        extra = "ignore"


# Create settings instance
settings = Settings()


def get_env_file() -> str:
    """Get the appropriate environment file based on ENV setting."""
    env_file = f".env.{settings.ENV}"
    if os.path.exists(env_file):
        return env_file
    return ".env"


# Update settings with environment-specific file
settings = Settings(_env_file=get_env_file()) 