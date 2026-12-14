"""Voice notes: fetch the audio from Meta and turn it into text with OpenAI."""
from datetime import datetime, timedelta, timezone
from typing import Optional

import httpx
from sqlalchemy import select

from core.config import settings
from core.database import AsyncSessionLocal
from core.logging import get_logger
from models.user import User
from models.whatsapp_messages import WhatsappMessage
from services.ai_agent.clients import get_openai_client
from services.whatsapp_service import whatsapp_service

logger = get_logger(__name__)

MAX_AUDIO_BYTES = 20 * 1024 * 1024  # OpenAI accepts up to 25 MB
OLD_VOICE_NOTE = timedelta(minutes=15)  # older ones are left alone, like older text messages
FILE_EXTENSIONS = {"audio/ogg": "ogg", "audio/mpeg": "mp3", "audio/mp4": "m4a", "audio/aac": "m4a", "audio/wav": "wav"}
LANGUAGE_CODES = {"english": "en", "spanish": "es", "german": "de"}
COULD_NOT_UNDERSTAND = {
    "en": "Sorry, I couldn't understand that voice message. Could you write it, or record it again?",
    "es": "Lo siento, no he podido entender el mensaje de voz. ¿Puedes escribirlo o grabarlo de nuevo?",
    "de": "Entschuldigung, ich konnte die Sprachnachricht nicht verstehen. Kannst du sie schreiben oder noch einmal aufnehmen?",
}


class VoiceNoteError(Exception):
    pass


async def download_voice_note(media_id: str) -> tuple[bytes, str]:
    """Returns the audio and its mime type. Meta gives a temporary link for each media id."""
    headers = {"Authorization": f"Bearer {settings.META_WHATSAPP_ACCESS_TOKEN}"}
    async with httpx.AsyncClient(timeout=30.0) as http:
        info = (await http.get(
            f"https://graph.facebook.com/{settings.META_WHATSAPP_API_VERSION}/{media_id}", headers=headers
        )).raise_for_status().json()
        if info.get("file_size", 0) > MAX_AUDIO_BYTES:
            raise VoiceNoteError("voice note is too large")
        audio = (await http.get(info["url"], headers=headers)).raise_for_status().content
    return audio, info.get("mime_type", "audio/ogg")


async def transcribe_audio(audio: bytes, mime_type: str, language_code: Optional[str] = None) -> str:
    extension = FILE_EXTENSIONS.get(mime_type.split(";")[0].strip(), "ogg")
    transcription = await get_openai_client().audio.transcriptions.create(
        model=settings.AI_AGENT_TRANSCRIPTION_MODEL,
        file=(f"voice.{extension}", audio, mime_type),
        language=language_code,
    )
    return transcription.text.strip()


async def transcribe_waiting_voice_notes(user: User, send_apology: bool = True):
    """Turns the user's new voice notes into text, saved as the message body. One that cannot be understood is
    marked transcription_failed (so it is not tried again) and the user is asked to write instead."""
    async with AsyncSessionLocal() as db:
        voice_notes = (await db.execute(
            select(WhatsappMessage).where(
                WhatsappMessage.user_id == user.id, WhatsappMessage.direction == "in",
                WhatsappMessage.message_type == "audio", WhatsappMessage.status == "received",
                WhatsappMessage.body.is_(None),
                WhatsappMessage.created_at > datetime.now(timezone.utc) - OLD_VOICE_NOTE,
            ).order_by(WhatsappMessage.id)
        )).scalars().all()
        failed = 0
        for voice_note in voice_notes:
            try:
                audio, mime_type = await download_voice_note(voice_note.payload["audio"]["id"])
                language_code = LANGUAGE_CODES.get((user.preferred_consultation_language or "").lower())
                text = await transcribe_audio(audio, mime_type, language_code)
                if not text:
                    raise VoiceNoteError("nothing was heard")
                voice_note.body = text
            except Exception as e:
                logger.error(f"Could not transcribe voice note {voice_note.wa_message_id} of user {user.id}: {e}")
                voice_note.status = "transcription_failed"
                failed += 1
        await db.commit()

    if failed and send_apology:
        language_code = LANGUAGE_CODES.get((user.preferred_consultation_language or "").lower(), "en")
        await whatsapp_service.send_text(user.phone_number, COULD_NOT_UNDERSTAND[language_code])
