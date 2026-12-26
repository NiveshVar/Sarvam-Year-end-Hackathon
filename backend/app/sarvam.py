"""Sarvam AI API client verified against https://docs.sarvam.ai/llms.txt.

Models used:
- Speech to text:  saaras:v4           (POST https://api.sarvam.ai/speech-to-text)
- Extraction LLM:  sarvam-105b         (POST https://api.sarvam.ai/v2/chat/completions)
- Translation:     sarvam-translate:v1 (POST https://api.sarvam.ai/translate, formal mode)
- Text to speech:  bulbul:v4-flash     (POST https://api.sarvam.ai/text-to-speech, mp3)

All endpoints authenticate via the `api-subscription-key` header.
LLM output is strictly validated against Pydantic `VoiceExtraction`.
"""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

import httpx
from pydantic import ValidationError

from backend.app.config import get_config, load_languages_config
from backend.app.schemas import VoiceExtraction

SARVAM_BASE_URL = "https://api.sarvam.ai"
STT_MODEL = "saaras:v4"
LLM_MODEL = "sarvam-105b"
TRANSLATE_MODEL = "sarvam-translate:v1"
TTS_MODEL = "bulbul:v4-flash"


class SarvamError(Exception):
    """Structured failure raised when a Sarvam API call or output validation fails."""

    def __init__(self, code: str, message: str, status_code: int = 503):
        super().__init__(message)
        self.code = code
        self.status_code = status_code


@dataclass(frozen=True)
class TranscriptResult:
    transcript: str
    language_code: str  # BCP-47 e.g. ta-IN, hi-IN, en-IN
    request_id: str | None = None


def _require_key(api_key: str | None = None) -> str:
    key = (api_key if api_key is not None else get_config().sarvam_api_key).strip()
    if not key:
        raise SarvamError("sarvam_key_missing", "SARVAM_API_KEY is not configured.", status_code=503)
    return key


def lang_entry(lang_code: str) -> dict[str, Any]:
    cfg = load_languages_config()
    for entry in cfg["languages"]:
        if entry["code"] == lang_code:
            return entry
    return next(e for e in cfg["languages"] if e["code"] == cfg["default"])


def bcp47_to_short(bcp47: str | None) -> str:
    if not bcp47:
        return "en"
    prefix = bcp47.split("-", 1)[0].lower()
    cfg = load_languages_config()
    valid = {e["code"] for e in cfg["languages"]}
    return prefix if prefix in valid else cfg["default"]


def short_to_bcp47(lang_code: str) -> str:
    return str(lang_entry(lang_code)["bcp47"])


def transcribe_audio(
    audio_bytes: bytes,
    filename: str = "recording.webm",
    content_type: str = "audio/webm",
    api_key: str | None = None,
    transport: httpx.BaseTransport | None = None,
) -> TranscriptResult:
    """Transcribe up to 30 seconds of Tamil, Hindi, English, or code-mixed audio using saaras:v4."""
    key = _require_key(api_key)
    if not audio_bytes:
        raise SarvamError("empty_audio", "Audio recording is empty.", status_code=400)

    try:
        with httpx.Client(timeout=30.0, transport=transport) as client:
            resp = client.post(
                f"{SARVAM_BASE_URL}/speech-to-text",
                headers={"api-subscription-key": key},
                data={"model": STT_MODEL, "mode": "transcribe"},
                files={"file": (filename, audio_bytes, content_type)},
            )
    except httpx.HTTPError as exc:
        raise SarvamError("stt_network_error", f"STT request failed: {exc}", status_code=503) from exc

    if resp.status_code != 200:
        raise SarvamError("stt_api_error", f"STT failed with HTTP {resp.status_code}", status_code=503)

    try:
        payload = resp.json()
    except ValueError as exc:
        raise SarvamError("stt_invalid_json", "STT returned invalid JSON.", status_code=502) from exc

    transcript = str(payload.get("transcript") or "").strip()
    if not transcript:
        raise SarvamError("stt_empty_transcript", "Could not detect speech in the recording.", status_code=422)

    language_code = str(payload.get("language_code") or "en-IN")
    return TranscriptResult(
        transcript=transcript,
        language_code=language_code,
        request_id=payload.get("request_id"),
    )


def _strip_code_fences(text: str) -> str:
    s = text.strip()
    if s.startswith("```"):
        lines = s.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        s = "\n".join(lines).strip()
    return s


def extract_absence_intent(
    transcript: str,
    reference_today: date,
    valid_shift_ids: list[str],
    api_key: str | None = None,
    transport: httpx.BaseTransport | None = None,
) -> VoiceExtraction:
    """Extract {intent, date_iso, shift_id, reason, unclear_fields} via sarvam-105b.

    Strictly validates output against Pydantic `VoiceExtraction`. Never invents values.
    """
    key = _require_key(api_key)
    tomorrow = reference_today + timedelta(days=1)
    shifts_csv = ", ".join(valid_shift_ids)

    system_prompt = (
        "You extract structured absence reports from Tamil, Hindi, English, or code-mixed "
        "(Tanglish/Hinglish) textile mill worker messages. "
        f"Today in Asia/Kolkata is {reference_today.isoformat()}. "
        f"Tomorrow in Asia/Kolkata is {tomorrow.isoformat()}. "
        f"Valid shift_id values are: [{shifts_csv}]. "
        "Return ONLY a single JSON object with these exact keys:\n"
        '{\n'
        '  "intent": "report_absence" or "unclear",\n'
        '  "date_iso": "YYYY-MM-DD" or null,\n'
        '  "shift_id": one of the valid shift_id values or null,\n'
        '  "reason": short string or null,\n'
        '  "unclear_fields": array of field names from ["date", "shift"] that are missing or ambiguous\n'
        '}\n'
        "Rules:\n"
        "- If the message is not clearly about being absent from a shift, set intent='unclear'.\n"
        "- Resolve 'today'/'இன்று'/'आज'/'aaj'/'inniki' to "
        f"{reference_today.isoformat()}.\n"
        "- Resolve 'tomorrow'/'நாளை'/'कल'/'kal'/'naalaikku' to "
        f"{tomorrow.isoformat()}.\n"
        "- Resolve 'day after tomorrow'/'நாளை மறுநாள்'/'परसों'/'parson' to "
        f"{(reference_today + timedelta(days=2)).isoformat()}.\n"
        "- NEVER guess a missing date or shift: return null and include it in unclear_fields."
    )

    body = {
        "model": LLM_MODEL,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": transcript},
        ],
        "response_format": {"type": "json_object"},
        "temperature": 0,
        "max_tokens": 300,
    }

    try:
        with httpx.Client(timeout=30.0, transport=transport) as client:
            resp = client.post(
                f"{SARVAM_BASE_URL}/v2/chat/completions",
                headers={"api-subscription-key": key, "Content-Type": "application/json"},
                json=body,
            )
    except httpx.HTTPError as exc:
        raise SarvamError("llm_network_error", f"Extraction request failed: {exc}", status_code=503) from exc

    if resp.status_code != 200:
        raise SarvamError("llm_api_error", f"Extraction failed with HTTP {resp.status_code}", status_code=503)

    try:
        outer = resp.json()
        content = outer["choices"][0]["message"]["content"]
        parsed = json.loads(_strip_code_fences(str(content)))
        if not isinstance(parsed, dict):
            raise ValueError("Expected JSON object")
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        return VoiceExtraction(
            intent="unclear",
            date_iso=None,
            shift_id=None,
            reason=None,
            unclear_fields=["date", "shift"],
            raw_payload={"error": f"invalid_json: {exc}"},
        )

    try:
        extraction = VoiceExtraction(
            intent=parsed.get("intent", "unclear"),
            date_iso=parsed.get("date_iso"),
            shift_id=parsed.get("shift_id"),
            reason=parsed.get("reason"),
            unclear_fields=parsed.get("unclear_fields") or [],
            raw_payload=parsed,
        )
    except ValidationError as exc:
        return VoiceExtraction(
            intent="unclear",
            date_iso=None,
            shift_id=None,
            reason=None,
            unclear_fields=["date", "shift"],
            raw_payload={"validation_error": str(exc), "parsed": parsed},
        )

    # Secondary strict Python validation: never allow invalid date or shift_id through
    unclear = set(extraction.unclear_fields)
    date_iso = extraction.date_iso
    if date_iso is not None:
        try:
            date.fromisoformat(date_iso)
        except ValueError:
            date_iso = None
            unclear.add("date")
    else:
        unclear.add("date")

    shift_id = extraction.shift_id
    if shift_id not in valid_shift_ids:
        shift_id = None
        unclear.add("shift")

    intent = extraction.intent
    if intent != "report_absence" or unclear:
        intent = "unclear"

    return VoiceExtraction(
        intent=intent,
        date_iso=date_iso,
        shift_id=shift_id,
        reason=extraction.reason.strip() if isinstance(extraction.reason, str) and extraction.reason.strip() else None,
        unclear_fields=sorted(unclear),
        raw_payload=parsed,
    )


def translate_text(
    text: str,
    source_lang_bcp47: str,
    target_lang_bcp47: str,
    api_key: str | None = None,
    transport: httpx.BaseTransport | None = None,
) -> str:
    """Translate transcript using sarvam-translate:v1 (formal mode only; explicit source language)."""
    cleaned = text.strip()
    if not cleaned:
        return ""
    if source_lang_bcp47 == target_lang_bcp47:
        return cleaned

    key = _require_key(api_key)
    body = {
        "input": cleaned[:2000],
        "source_language_code": source_lang_bcp47,
        "target_language_code": target_lang_bcp47,
        "model": TRANSLATE_MODEL,
        "mode": "formal",
    }

    try:
        with httpx.Client(timeout=30.0, transport=transport) as client:
            resp = client.post(
                f"{SARVAM_BASE_URL}/translate",
                headers={"api-subscription-key": key, "Content-Type": "application/json"},
                json=body,
            )
    except httpx.HTTPError as exc:
        raise SarvamError("translate_network_error", f"Translation request failed: {exc}", status_code=503) from exc

    if resp.status_code != 200:
        raise SarvamError("translate_api_error", f"Translation failed with HTTP {resp.status_code}", status_code=503)

    try:
        payload = resp.json()
        translated = str(payload["translated_text"]).strip()
    except (ValueError, KeyError, TypeError) as exc:
        raise SarvamError("translate_invalid_response", "Translation returned invalid payload.", status_code=502) from exc

    return translated


def synthesize_speech(
    text: str,
    lang_code: str,
    api_key: str | None = None,
    transport: httpx.BaseTransport | None = None,
) -> bytes:
    """Synthesize MP3 speech using bulbul:v4-flash and verified persona IDs from locales/languages.json."""
    cleaned = text.strip()
    if not cleaned:
        raise SarvamError("empty_tts_text", "Cannot synthesize empty text.", status_code=400)

    key = _require_key(api_key)
    entry = lang_entry(lang_code)
    speaker = entry.get("tts_speaker")
    if not speaker:
        raise SarvamError("tts_speaker_missing", f"No TTS speaker configured for {lang_code!r}.", status_code=500)

    body = {
        "text": cleaned[:2500],
        "language_code": entry["bcp47"],
        "model": TTS_MODEL,
        "speaker": speaker,
        "output_audio_codec": "mp3",
        "enable_preprocessing": True,
    }

    try:
        with httpx.Client(timeout=30.0, transport=transport) as client:
            resp = client.post(
                f"{SARVAM_BASE_URL}/text-to-speech",
                headers={"api-subscription-key": key, "Content-Type": "application/json"},
                json=body,
            )
    except httpx.HTTPError as exc:
        raise SarvamError("tts_network_error", f"TTS request failed: {exc}", status_code=503) from exc

    if resp.status_code != 200:
        raise SarvamError("tts_api_error", f"TTS failed with HTTP {resp.status_code}", status_code=503)

    try:
        payload = resp.json()
        audio_b64 = payload["audios"][0]
        return base64.b64decode(audio_b64)
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise SarvamError("tts_invalid_response", "TTS returned invalid audio payload.", status_code=502) from exc
