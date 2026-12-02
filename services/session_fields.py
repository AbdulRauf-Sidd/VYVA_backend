from typing import Any, Optional

# ElevenLabs key -> ElevenLabsSessions column
SENTIMENT_FIELDS = {
    "overall_label": "sentiment_label",
    "overall_sentiment_score": "sentiment_score",
    "overall_frustration_score": "frustration_score",
    "min_user_sentiment_score": "min_user_sentiment_score",
    "max_user_frustration_score": "max_user_frustration_score",
    "num_scored_user_turns": "sentiment_scored_turns",
}


def _find_sentiment(analysis: Optional[dict], payload: Optional[dict]) -> Optional[dict]:
    """The sentiment block, from analysis or (fallback) the raw webhook payload."""
    for source in (
        analysis,
        ((payload or {}).get("data") or {}).get("analysis"),
        (payload or {}).get("data"),
    ):
        if isinstance(source, dict) and isinstance(source.get("sentiment_analysis"), dict):
            return source["sentiment_analysis"]
    return None


def extract_sentiment(analysis: Optional[dict], payload: Optional[dict] = None) -> dict:
    """Column values for a call's sentiment, or {} if the call has none."""
    block = _find_sentiment(analysis, payload)
    if not block:
        return {}
    values = {}
    for key, column in SENTIMENT_FIELDS.items():
        value: Any = block.get(key)
        if value is None:
            continue
        if column == "sentiment_label":
            values[column] = str(value)[:20]
        elif column == "sentiment_scored_turns":
            try:
                values[column] = int(value)
            except (TypeError, ValueError):
                pass
        else:
            try:
                values[column] = float(value)
            except (TypeError, ValueError):
                pass
    return values


def extract_direction(call_metadata: Optional[dict], payload: Optional[dict] = None) -> Optional[str]:
    """'outbound' / 'inbound' from metadata.phone_call.direction, or None (e.g. a web conversation with no phone leg)."""
    data = (payload or {}).get("data") or {}
    for source in (call_metadata, data.get("metadata")):
        phone_call = (source or {}).get("phone_call") if isinstance(source, dict) else None
        if isinstance(phone_call, dict) and phone_call.get("direction"):
            return str(phone_call["direction"]).lower()[:10]
    return None


def extract_session_fields(analysis, call_metadata, payload) -> dict:
    """All derived columns for a session row."""
    values = extract_sentiment(analysis, payload)
    direction = extract_direction(call_metadata, payload)
    if direction:
        values["direction"] = direction
    return values
