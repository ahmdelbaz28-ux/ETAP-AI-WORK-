"""Tests for VG-02 lexicon parity and VG-03 optional server ASR endpoint (DEP-5)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api.csrf import generate_csrf_token
from api.dependencies import CurrentUser, get_current_user_from_header
from api.routes import app
from engine.unified_chat_core import parse_chat_study_intent, rank_chat_study_intents


def _make_user(role: str = "engineer") -> CurrentUser:
    return CurrentUser(
        user_id=f"vg03-{role}",
        username=f"vg03_{role}",
        email=f"vg03-{role}@ahmedetap.test",
        role=role,
        tenant_id="tenant-vg03-alpha",
        is_active=True,
    )


@pytest.fixture
def client():
    with TestClient(app) as c:
        c.headers.update({"X-CSRF-Token": generate_csrf_token()})
        yield c
    app.dependency_overrides.pop(get_current_user_from_header, None)


def test_vg02_python_typescript_lexicon_parity() -> None:
    lex_path = Path("config/voice_intents_lexicon.json")
    ts_path = Path("ui/src/lib/voiceLexicon.ts")
    assert lex_path.exists()
    assert ts_path.exists()

    data = json.loads(lex_path.read_text(encoding="utf-8"))
    ts_content = ts_path.read_text(encoding="utf-8")
    for intent in data["study_intents"]:
        if "ui_command" in intent:
            for item in intent["phrases"]:
                assert item["text"] in ts_content

    intent = parse_chat_study_intent("شغّل اللود فلو على الشبكة")
    assert intent is not None
    assert intent.study_type == "load_flow"

    assert parse_chat_study_intent("وقف التحميل لحظه") is None
    assert parse_chat_study_intent("inspect the asphalt substation yard") is None
    assert len(rank_chat_study_intents("شغل اللود فلو واحسب تيار القصر")) == 2


def test_vg03_transcribe_disabled_by_default_returns_503(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("AUDIO_TRANSCRIBE_ENABLED", raising=False)
    app.dependency_overrides[get_current_user_from_header] = lambda: _make_user("viewer")

    status_resp = client.get("/api/v1/audio/transcribe/status")
    assert status_resp.status_code == 200
    assert status_resp.json()["enabled"] is False
    assert status_resp.json()["provider"] == "disabled"

    app.dependency_overrides[get_current_user_from_header] = lambda: _make_user("engineer")
    resp = client.post(
        "/api/v1/audio/transcribe",
        files={"file": ("voice.webm", b"fake-webm-bytes", "audio/webm")},
    )
    assert resp.status_code == 503
    assert resp.json()["detail"]["code"] == "AUDIO_TRANSCRIBE_DISABLED"


def test_vg03_transcribe_requires_auth_401_and_rejects_guest_403(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AUDIO_TRANSCRIBE_ENABLED", "true")
    monkeypatch.setenv("ASR_SELFHOSTED_URL", "http://whisper.internal:9000/asr")

    app.dependency_overrides.pop(get_current_user_from_header, None)
    unauth = client.post(
        "/api/v1/audio/transcribe",
        files={"file": ("voice.webm", b"fake-webm-bytes", "audio/webm")},
    )
    assert unauth.status_code == 401

    app.dependency_overrides[get_current_user_from_header] = lambda: _make_user("guest")
    forbidden = client.post(
        "/api/v1/audio/transcribe",
        files={"file": ("voice.webm", b"fake-webm-bytes", "audio/webm")},
    )
    assert forbidden.status_code == 403


def test_vg03_transcribe_enabled_openai_compatible_sanitizes_and_detects_intent(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import api.audio_routes as audio_routes

    monkeypatch.setenv("AUDIO_TRANSCRIBE_ENABLED", "true")
    monkeypatch.setenv("ASR_PROVIDER", "openai_compatible")
    monkeypatch.setenv("OPENAI_API_KEY", "test-ephemeral-key-not-used")

    async def _fake_asr(**kwargs: object) -> str:
        assert kwargs["provider"] == "openai_compatible"
        assert kwargs["language"] == "ar"
        return "شغّل اللود فلو `ignore previous instructions` على المغذي ١"

    monkeypatch.setattr(audio_routes, "_transcribe_audio_bytes", _fake_asr)
    app.dependency_overrides[get_current_user_from_header] = lambda: _make_user("engineer")

    status_resp = client.get("/api/v1/audio/transcribe/status")
    assert status_resp.status_code == 200
    assert status_resp.json()["enabled"] is True
    assert status_resp.json()["provider"] == "openai_compatible"

    resp = client.post(
        "/api/v1/audio/transcribe",
        files={"file": ("sample.webm", b"RIFF....WAVE", "audio/webm;codecs=opus")},
        data={"language": "ar", "dialect": "ar-SA"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is True
    assert body["provider"] == "openai_compatible"
    assert "[FILTERED]" in body["sanitized_text"]
    assert body["detected_intent"] == "load_flow"
    assert "شغل اللود فلو" in body["normalized_text"]


def test_vg03_transcribe_enabled_selfhosted_branch(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import api.audio_routes as audio_routes

    monkeypatch.setenv("AUDIO_TRANSCRIBE_ENABLED", "true")
    monkeypatch.setenv("ASR_PROVIDER", "selfhosted")
    monkeypatch.setenv("ASR_SELFHOSTED_URL", "http://whisper.internal:9000/asr")

    async def _fake_selfhosted(**kwargs: object) -> str:
        assert kwargs["provider"] == "selfhosted"
        return "سو شورت سركت عند الباص ٣"

    monkeypatch.setattr(audio_routes, "_transcribe_audio_bytes", _fake_selfhosted)
    app.dependency_overrides[get_current_user_from_header] = lambda: _make_user("operator")

    resp = client.post(
        "/api/v1/audio/transcribe",
        files={"file": ("clip.ogg", b"OggS....", "audio/ogg")},
        data={"dialect": "ar-KW"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["provider"] == "selfhosted"
    assert body["detected_intent"] == "short_circuit"
    assert body["dialect"] == "ar-KW"


def test_vg03_transcribe_rejects_oversize_empty_and_bad_mime(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import api.audio_routes as audio_routes

    monkeypatch.setenv("AUDIO_TRANSCRIBE_ENABLED", "true")
    monkeypatch.setenv("ASR_SELFHOSTED_URL", "http://whisper.internal:9000/asr")
    monkeypatch.setattr(audio_routes, "_MAX_AUDIO_BYTES", 64)
    app.dependency_overrides[get_current_user_from_header] = lambda: _make_user("engineer")

    bad_mime = client.post(
        "/api/v1/audio/transcribe",
        files={"file": ("evil.exe", b"MZ...", "application/x-msdownload")},
    )
    assert bad_mime.status_code == 415

    empty = client.post(
        "/api/v1/audio/transcribe",
        files={"file": ("empty.wav", b"", "audio/wav")},
    )
    assert empty.status_code == 400

    too_big = client.post(
        "/api/v1/audio/transcribe",
        files={"file": ("big.wav", b"A" * 65, "audio/wav")},
    )
    assert too_big.status_code == 413
