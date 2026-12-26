"""Mocked deterministic voice tests covering Tamil, Hindi, English, invalid LLM, Translate, and fallbacks."""

from __future__ import annotations

import base64
import json
from datetime import date, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.app.config import today_ist
from backend.app.db import Base, get_db, make_engine, make_session_factory
from backend.app.main import app
from backend.app.sarvam import (
    SarvamError,
    extract_absence_intent,
    synthesize_speech,
    transcribe_audio,
    translate_text,
)
from backend.app.seed import demo_date_for, seed_demo_data


def _mock_transport(handler) -> httpx.MockTransport:
    return httpx.MockTransport(handler)


@pytest.mark.parametrize(
    "lang_code,bcp47,sample_text,expected_speaker",
    [
        ("ta", "ta-IN", "நாளை காலை ஷிஃப்ட்டுக்கு வர முடியாது காய்ச்சல்", "nila_ta_customer"),
        ("hi", "hi-IN", "कल सुबह की शिफ्ट में नहीं आ सकता बुखार है", "aparna_hi_customer"),
        ("en", "en-IN", "I cannot come for tomorrow morning shift, fever", "aparna_en_companion"),
    ],
)
def test_sarvam_client_all_three_languages_mocked(
    lang_code: str, bcp47: str, sample_text: str, expected_speaker: str
) -> None:
    ref_today = date(2026, 12, 26)
    tomorrow = (ref_today + timedelta(days=1)).isoformat()
    seen: list[tuple[str, dict]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        assert req.headers.get("api-subscription-key") == "test-key"
        path = req.url.path
        if path == "/speech-to-text":
            return httpx.Response(200, json={"transcript": sample_text, "language_code": bcp47, "request_id": "r1"})
        if path == "/v2/chat/completions":
            body = json.loads(req.content)
            seen.append((path, body))
            assert body["model"] == "sarvam-105b"
            assert body["response_format"] == {"type": "json_object"}
            content = json.dumps(
                {
                    "intent": "report_absence",
                    "date_iso": tomorrow,
                    "shift_id": "morning",
                    "reason": "fever",
                    "unclear_fields": [],
                }
            )
            return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})
        if path == "/translate":
            body = json.loads(req.content)
            seen.append((path, body))
            assert body["model"] == "sarvam-translate:v1"
            assert body["mode"] == "formal"
            assert body["source_language_code"] == bcp47
            return httpx.Response(200, json={"translated_text": "Cannot attend tomorrow morning shift due to fever."})
        if path == "/text-to-speech":
            body = json.loads(req.content)
            seen.append((path, body))
            assert body["model"] == "bulbul:v4-flash"
            assert body["speaker"] == expected_speaker
            assert body["language_code"] == bcp47
            return httpx.Response(200, json={"audios": [base64.b64encode(b"FAKE_MP3").decode("ascii")]})
        return httpx.Response(404)

    transport = _mock_transport(handler)

    stt = transcribe_audio(b"FAKE_WAV", "a.wav", "audio/wav", api_key="test-key", transport=transport)
    assert stt.transcript == sample_text and stt.language_code == bcp47

    ext = extract_absence_intent(
        stt.transcript, ref_today, ["morning", "afternoon", "night"], api_key="test-key", transport=transport
    )
    assert ext.intent == "report_absence"
    assert ext.date_iso == tomorrow
    assert ext.shift_id == "morning"
    assert ext.reason == "fever"

    if bcp47 != "en-IN":
        tr = translate_text(sample_text, bcp47, "en-IN", api_key="test-key", transport=transport)
        assert "tomorrow morning" in tr.lower()
    else:
        # Same language skips translation HTTP call
        assert translate_text(sample_text, "en-IN", "en-IN", api_key="test-key", transport=transport) == sample_text

    mp3 = synthesize_speech("Hello", lang_code, api_key="test-key", transport=transport)
    assert mp3 == b"FAKE_MP3"


def test_invalid_or_unclear_llm_output_never_invents_values() -> None:
    ref_today = date(2026, 12, 26)

    # 1. Malformed JSON from LLM -> unclear
    bad_json = _mock_transport(
        lambda _req: httpx.Response(200, json={"choices": [{"message": {"content": "sorry not json"}}]})
    )
    ext1 = extract_absence_intent("hello", ref_today, ["morning", "afternoon", "night"], api_key="k", transport=bad_json)
    assert ext1.intent == "unclear"
    assert ext1.date_iso is None and ext1.shift_id is None

    # 2. Hallucinated shift_id & invalid date -> stripped and flagged unclear
    bad_fields = _mock_transport(
        lambda _req: httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "intent": "report_absence",
                                    "date_iso": "tomorrowish",
                                    "shift_id": "midnight_party",
                                    "reason": "sick",
                                    "unclear_fields": [],
                                }
                            )
                        }
                    }
                ]
            },
        )
    )
    ext2 = extract_absence_intent("sick", ref_today, ["morning", "afternoon", "night"], api_key="k", transport=bad_fields)
    assert ext2.intent == "unclear"
    assert ext2.date_iso is None and ext2.shift_id is None
    assert set(ext2.unclear_fields) == {"date", "shift"}


def test_voice_api_endpoints_and_fallbacks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_file = tmp_path / "voice.db"
    url = f"sqlite:///{db_file.as_posix()}"
    monkeypatch.setenv("SUPERVISOR_PIN", "4321")
    monkeypatch.setenv("SESSION_SECRET", "voice-test-secret-123456")
    monkeypatch.setenv("AUDIO_UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setenv("SARVAM_API_KEY", "mock-key")

    engine = make_engine(url)
    Base.metadata.create_all(engine)
    factory = make_session_factory(engine)
    with factory() as db:
        seed_demo_data(db, base_today=today_ist())
        db.commit()

    def _override_db():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_db
    client = TestClient(app)
    try:
        headers = {"Authorization": f"Bearer {client.post('/api/supervisor/login', json={'pin': '4321'}).json()['token']}"}
        workers = client.get("/api/supervisor/workers", headers=headers).json()
        ravi = next(w for w in workers if w["name"] == "Ravi")
        ravi_token = ravi["portal_link"]["token"]
        demo_day = demo_date_for(today_ist()).isoformat()

        # Mock STT failure -> endpoint returns 503 with fallback="typed"
        def fail_stt(*_a, **_kw):
            raise SarvamError("stt_api_error", "boom", status_code=503)

        monkeypatch.setattr("backend.app.routers.voice.transcribe_audio", fail_stt)
        r_fail = client.post(
            f"/api/worker/portal/{ravi_token}/voice-draft",
            files={"file": ("clip.webm", b"AUDIO", "audio/webm")},
        )
        assert r_fail.status_code == 503
        assert r_fail.json()["detail"]["fallback"] == "typed"

        # Mock full Tamil voice draft + confirm + supervisor translate + audio fetch
        from backend.app.sarvam import TranscriptResult
        from backend.app.schemas import VoiceExtraction

        monkeypatch.setattr(
            "backend.app.routers.voice.transcribe_audio",
            lambda **_kw: TranscriptResult("நாளை காலை வர முடியாது", "ta-IN", "req1"),
        )
        monkeypatch.setattr(
            "backend.app.routers.voice.extract_absence_intent",
            lambda **_kw: VoiceExtraction(
                intent="report_absence", date_iso=demo_day, shift_id="morning", reason="fever", unclear_fields=[]
            ),
        )
        monkeypatch.setattr("backend.app.routers.voice.synthesize_speech", lambda *_a, **_kw: b"MP3BYTES")
        monkeypatch.setattr(
            "backend.app.routers.voice.translate_text",
            lambda *_a, **_kw: "Cannot come tomorrow morning",
        )

        draft_res = client.post(
            f"/api/worker/portal/{ravi_token}/voice-draft",
            files={"file": ("clip.webm", b"AUDIOBYTES", "audio/webm")},
        )
        assert draft_res.status_code == 200
        draft = draft_res.json()
        assert draft["transcript_lang"] == "ta"
        assert draft["readback_audio_b64"] is not None

        confirm_res = client.post(
            f"/api/worker/portal/{ravi_token}/voice-confirm",
            json={
                "audio_id": draft["audio_id"],
                "date": demo_day,
                "shift_id": "morning",
                "reason": "fever",
                "transcript": draft["transcript"],
                "transcript_lang": draft["transcript_lang"],
            },
        )
        assert confirm_res.status_code == 201
        ab_id = confirm_res.json()["id"]

        # Supervisor translates transcript (first call hits Sarvam Translate, second hits cache)
        tr1 = client.get(f"/api/supervisor/absences/{ab_id}/translate?lang=en", headers=headers)
        assert tr1.status_code == 200 and tr1.json()["cached"] is False
        assert tr1.json()["translated_transcript"] == "Cannot come tomorrow morning"

        tr2 = client.get(f"/api/supervisor/absences/{ab_id}/translate?lang=en", headers=headers)
        assert tr2.status_code == 200 and tr2.json()["cached"] is True

        # Audio stored in DB (not disk) and requires supervisor auth
        assert client.get(f"/api/voice/audio/{ab_id}").status_code == 401
        audio_res = client.get(f"/api/voice/audio/{ab_id}", headers=headers)
        assert audio_res.status_code == 200 and audio_res.content == b"AUDIOBYTES"
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_cover_voice_answer_endpoint_mocked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests /api/worker/cover/{token}/voice-answer: plan gate, yes/no/unclear, and repeat-back."""
    db_file = tmp_path / "voice_answer.db"
    url = f"sqlite:///{db_file.as_posix()}"
    monkeypatch.setenv("SUPERVISOR_PIN", "4321")
    monkeypatch.setenv("SESSION_SECRET", "voice-answer-test-secret-123456")
    monkeypatch.setenv("SARVAM_API_KEY", "mock-key")

    engine = make_engine(url)
    Base.metadata.create_all(engine)
    factory = make_session_factory(engine)
    with factory() as db:
        seed_demo_data(db, base_today=today_ist())
        db.commit()

    def _override_db():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_db
    client = TestClient(app)
    try:
        headers = {"Authorization": f"Bearer {client.post('/api/supervisor/login', json={'pin': '4321'}).json()['token']}"}
        workers = client.get("/api/supervisor/workers", headers=headers).json()
        ravi = next(w for w in workers if w["name"] == "Ravi")
        demo_day = demo_date_for(today_ist()).isoformat()

        ab = client.post(
            "/api/supervisor/absences",
            json={"worker_id": ravi["id"], "date": demo_day, "shift_id": "morning"},
            headers=headers,
        ).json()
        token_before = ab["active_plan_requests"][0]["token"] if "token" in ab["active_plan_requests"][0] else None

        # Approve plan so cover link becomes active
        ap = client.post(f"/api/supervisor/absences/{ab['id']}/approve-plan", headers=headers).json()["absence"]
        cover_token = ap["active_plan_requests"][0]["cover_link"].rsplit("/", 1)[-1]
        assert token_before is None  # Cover link/token hidden before approval

        from backend.app.sarvam import TranscriptResult

        monkeypatch.setattr("backend.app.routers.voice.synthesize_speech", lambda *_a, **_kw: b"MP3_REPEAT")

        # 1. YES answer
        monkeypatch.setattr(
            "backend.app.routers.voice.transcribe_audio",
            lambda **_kw: TranscriptResult("ஆமாம், நான் வருகிறேன்", "ta-IN", "r1"),
        )
        monkeypatch.setattr("backend.app.routers.voice._classify_yes_no_strict", lambda _t: "yes")
        res_yes = client.post(
            f"/api/worker/cover/{cover_token}/voice-answer",
            files={"file": ("ans.webm", b"AUDIO", "audio/webm")},
        )
        assert res_yes.status_code == 200
        assert res_yes.json()["answer"] == "yes"
        assert res_yes.json()["repeat_back_audio_b64"] is not None

        # 2. NO answer
        monkeypatch.setattr("backend.app.routers.voice._classify_yes_no_strict", lambda _t: "no")
        res_no = client.post(
            f"/api/worker/cover/{cover_token}/voice-answer",
            files={"file": ("ans.webm", b"AUDIO", "audio/webm")},
        )
        assert res_no.status_code == 200 and res_no.json()["answer"] == "no"

        # 3. UNCLEAR answer (never treated as yes; request stays pending!)
        monkeypatch.setattr("backend.app.routers.voice._classify_yes_no_strict", lambda _t: "unclear")
        res_unclear = client.post(
            f"/api/worker/cover/{cover_token}/voice-answer",
            files={"file": ("ans.webm", b"AUDIO", "audio/webm")},
        )
        assert res_unclear.status_code == 200 and res_unclear.json()["answer"] == "unclear"
        assert client.get(f"/api/worker/cover/{cover_token}").json()["status"] == "pending"

        # 4. Revoked cover link -> 410
        req_id = ap["active_plan_requests"][0]["id"]
        client.post(f"/api/supervisor/cover-requests/{req_id}/revoke", headers=headers)
        res_rev = client.post(
            f"/api/worker/cover/{cover_token}/voice-answer",
            files={"file": ("ans.webm", b"AUDIO", "audio/webm")},
        )
        assert res_rev.status_code == 410
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_classify_yes_no_strict_invalid_output_returns_unclear(monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.app.routers.voice import _classify_yes_no_strict

    monkeypatch.setenv("SARVAM_API_KEY", "mock-key")

    class FakeClient:
        def __init__(self, **_kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def post(self, *_a, **_kw):
            return httpx.Response(200, json={"choices": [{"message": {"content": '{"answer": "maybe"}'}}]})

    monkeypatch.setattr(httpx, "Client", FakeClient)
    assert _classify_yes_no_strict("maybe later") == "unclear"
