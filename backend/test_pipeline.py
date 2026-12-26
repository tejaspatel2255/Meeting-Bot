import os
import sys
import time
import io
import soundfile as sf
import numpy as np

# Add backend directory to system path
sys.path.append(os.path.dirname(os.path.abspath(__file__)))
os.environ["TESTING"] = "True"
import config
config.Config.GEMINI_API_KEY = ""
config.Config.GROQ_API_KEY = ""
config.Config.HF_TOKEN = ""

from transcriber import transcribe_chunk
from gemini_client import analyze_line, generate_summary
from knowledge_base import scan_for_jargon

def run_test(name, test_func):
    print(f"Running {name}...")
    start_time = time.time()
    try:
        test_func()
        duration = (time.time() - start_time) * 1000
        print(f"  [PASS] {name} succeeded in {duration:.2f} ms\n")
        return True
    except Exception as e:
        duration = (time.time() - start_time) * 1000
        print(f"  [FAIL] {name} failed in {duration:.2f} ms: {e}\n")
        return False

def test_transcribe_chunk():
    # Generate a simple 1-second sine wave at 440Hz (non-speech)
    samplerate = 16000
    duration = 1.0
    t = np.linspace(0, duration, int(samplerate * duration), endpoint=False)
    data = 0.5 * np.sin(2 * np.pi * 440.0 * t)

    # Write wav bytes in-memory
    wav_buffer = io.BytesIO()
    sf.write(wav_buffer, data, samplerate, format='WAV', subtype='PCM_16')
    wav_bytes = wav_buffer.getvalue()

    # Transcribe chunk
    result = transcribe_chunk(wav_bytes)
    print(f"    Transcribe output: '{result}'")
    assert result is None or isinstance(result, str), "transcribe_chunk must return a string or None"


def test_cpu_only_and_socketio_threading():
    import torch
    import app as app_module

    assert torch.cuda.is_available() is False, "CUDA must not be available on CPU-only host"
    assert torch.version.cuda is None, "torch.version.cuda must be None"
    assert app_module.socketio.async_mode == "threading", f"Expected async_mode='threading', got {app_module.socketio.async_mode}"
    assert not hasattr(app_module, "INDUSTRY_DATA"), "INDUSTRY_DATA fake fallback must be deleted"
    expected_cache_root = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".cache")
    assert os.path.abspath(os.environ.get("HF_HOME", "")).startswith(expected_cache_root), "HF_HOME must stay inside project .cache"
    assert os.path.abspath(os.environ.get("TORCH_HOME", "")).startswith(expected_cache_root), "TORCH_HOME must stay inside project .cache"


def test_frontend_served_and_health_endpoint():
    import app as app_module

    client = app_module.app.test_client()
    res_root = client.get("/")
    assert res_root.status_code == 200
    html = res_root.get_data(as_text=True)
    assert "VibeNote AI" in html
    assert "/js/app.js" in html
    res_js = client.get("/js/app.js")
    assert res_js.status_code == 200
    assert "/api/sessions/active" in res_js.get_data(as_text=True)

    res_health = client.get("/api/health")
    assert res_health.status_code == 200
    health = res_health.get_json()
    assert health["status"] == "online"
    assert health["engine"] == "Flask + Flask-SocketIO (threading)"


def _get_authed_client(app_module, prefix="user"):
    import uuid
    email = f"{prefix}_{uuid.uuid4().hex[:8]}@example.com"
    password = "secret-password-123"
    client = app_module.app.test_client()
    res = client.post("/api/auth/register", json={"email": email, "password": password, "name": prefix})
    assert res.status_code == 201, res.get_data(as_text=True)
    return client, email, password


def test_shared_active_sessions_and_idempotent_end():
    from unittest.mock import patch
    import app as app_module

    client, _, _ = _get_authed_client(app_module, "shared")

    # Clear any active sessions first
    for sid in list(app_module.state_manager.list_active()):
        app_module.state_manager.end(sid)

    # Mic session should NOT appear as extension_session
    res_mic = client.post("/api/join", json={"url": "http://localhost", "mode": "mic", "industry": "manufacturing"})
    assert res_mic.status_code == 200
    mic_sid = res_mic.get_json()["session_id"]

    active_1 = client.get("/api/sessions/active").get_json()
    assert active_1["extension_session"] is None

    # Extension session SHOULD appear as extension_session
    res_ext = client.post("/api/join", json={"url": "https://meet.google.com/abc", "mode": "extension", "industry": "manufacturing"})
    assert res_ext.status_code == 200
    ext_sid = res_ext.get_json()["session_id"]

    active_2 = client.get("/api/sessions/active").get_json()
    assert active_2["extension_session"] is not None
    assert active_2["extension_session"]["session_id"] == ext_sid
    assert active_2["extension_session"]["mode"] == "extension"

    # Add one speech line so summary runs once
    app_module.state_manager.append(ext_sid, "transcript", {"speaker": "Speaker 1", "text": "Testing shared end.", "timestamp": "0:05", "emotion": "Neutral"})
    app_module.state_manager.append(ext_sid, "emotions", "Neutral")

    with patch.object(app_module.gemini_client, "generate_summary", return_value={
        "summary": "Shared session summary.",
        "key_topics": ["Testing"],
        "decisions": [],
        "action_items": [],
        "emotional_insights": [],
        "overall_sentiment": "Neutral",
    }) as mock_sum, patch.object(app_module.gemini_client, "extract_topics", return_value=["Testing"]):
        end_1 = client.post("/api/end", json={"session_id": ext_sid})
        end_2 = client.post("/api/end", json={"session_id": ext_sid})
        assert end_1.status_code == 200 and end_2.status_code == 200
        assert end_1.get_json()["status"] == "success"
        d1, d2 = end_1.get_json(), end_2.get_json()
        assert d2["status"] == d1["status"]
        assert d2["session_id"] == d1["session_id"]
        assert d2["summary"] == d1["summary"]
        assert mock_sum.call_count == 1

    # Clean up mic session
    client.post("/api/end", json={"session_id": mic_sid})


def test_join_mode_validation_and_bot_guard():
    from unittest.mock import patch
    import app as app_module

    client, _, _ = _get_authed_client(app_module, "joinguard")

    with patch.object(app_module.bot_launcher, "launch_bot") as mock_launch:
        # Missing or invalid mode -> 400
        res_missing = client.post("/api/join", json={"url": "https://meet.google.com/abc", "industry": "manufacturing"})
        assert res_missing.status_code == 400, f"Expected 400 for missing mode, got {res_missing.status_code}"

        res_bad = client.post("/api/join", json={"url": "https://meet.google.com/abc", "mode": "invalid"})
        assert res_bad.status_code == 400, f"Expected 400 for invalid mode, got {res_bad.status_code}"
        assert mock_launch.call_count == 0

        # Mic mode -> never launches bot
        res_mic = client.post("/api/join", json={"url": "http://localhost", "mode": "mic", "industry": "manufacturing"})
        assert res_mic.status_code == 200
        assert res_mic.get_json()["mode"] == "mic"
        assert mock_launch.call_count == 0

        # Extension mode -> never launches bot
        res_ext = client.post("/api/join", json={"url": "https://meet.google.com/abc", "mode": "extension", "industry": "manufacturing"})
        assert res_ext.status_code == 200
        assert res_ext.get_json()["mode"] == "extension"
        assert mock_launch.call_count == 0

        # Bot mode -> launches bot
        mock_launch.return_value = "Google Meet"
        res_bot = client.post("/api/join", json={"url": "https://meet.google.com/abc", "mode": "bot", "industry": "manufacturing"})
        assert res_bot.status_code == 200
        assert res_bot.get_json()["mode"] == "bot"
        assert mock_launch.call_count == 1


def test_silent_session_no_fake_data():
    from unittest.mock import patch
    import app as app_module

    client, _, _ = _get_authed_client(app_module, "silent")
    join_res = client.post("/api/join", json={"url": "http://localhost", "mode": "mic", "industry": "manufacturing", "email": "test@example.com"})
    assert join_res.status_code == 200
    session_id = join_res.get_json()["session_id"]

    with patch.object(app_module.gemini_client, "generate_summary") as mock_summary, \
         patch.object(app_module.db, "save_summary") as mock_save_summary, \
         patch.object(app_module.email_sender, "send_meeting_report") as mock_email:
        end_res = client.post("/api/end", json={"session_id": session_id})
        assert end_res.status_code == 200
        body = end_res.get_json()
        assert body["status"] == "no_speech"
        assert body["message"] == "No speech detected"
        assert body["transcript"] == []
        assert body["summary"] == ""
        assert mock_summary.call_count == 0
        assert mock_save_summary.call_count == 0
        assert mock_email.call_count == 0


def test_silent_upload_emits_no_speech_report():
    import tempfile
    from unittest.mock import patch
    import app as app_module

    # Create silent 2s WAV file
    samplerate = 16000
    silence = np.zeros(samplerate * 2, dtype=np.float32)
    with tempfile.NamedTemporaryFile(delete=False, suffix=".wav") as tf:
        temp_path = tf.name
    sf.write(temp_path, silence, samplerate)

    meeting_id = "sess_silent_upload_test"
    app_module.state_manager.create(meeting_id, "manufacturing", mode="mic")

    emitted = []
    with patch.object(app_module, "transcribe_file", return_value=[]), \
         patch.object(app_module, "diarize_with_status") as mock_diar, \
         patch.object(app_module.gemini_client, "generate_summary") as mock_summary, \
         patch.object(app_module.socketio, "emit", side_effect=lambda ev, data, room=None: emitted.append((ev, data, room))):
        app_module.process_uploaded_file(temp_path, "manufacturing", meeting_id)

    assert mock_diar.call_count == 0
    assert mock_summary.call_count == 0
    final_events = [d for ev, d, _r in emitted if ev == "final_report"]
    assert len(final_events) == 1
    assert final_events[0]["status"] == "no_speech"
    assert final_events[0]["message"] == "No speech detected"
    assert final_events[0]["transcript"] == []


def test_bot_process_audio_saves_to_history():
    from unittest.mock import patch
    import app as app_module
    from bot.base_bot import BaseBot, AUDIO_CAPTURE_INIT_SCRIPT

    assert "TARGET_SAMPLES = 80000" in AUDIO_CAPTURE_INIT_SCRIPT, "Bot capture script must buffer 5s (80000 samples)"

    client, _, _ = _get_authed_client(app_module, "bothist")
    with patch.object(app_module.bot_launcher, "launch_bot", return_value="Google Meet"):
        res = client.post("/api/join", json={"url": "https://meet.google.com/bot-hist", "mode": "bot", "industry": "manufacturing"})
        assert res.status_code == 200
        sid = res.get_json()["session_id"]

    class DummyBot(BaseBot):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.leave_thread = None

        def join(self):
            self.status = "live"

        def capture_audio(self):
            self._send_audio_chunk(b"fake_wav_bytes")
            self.stop()

        def leave(self):
            self.leave_thread = threading.current_thread().name

    import threading
    bot = DummyBot("https://meet.google.com/bot-hist", sid, "manufacturing", app_module.socketio, audio_processor=app_module.process_audio)
    with patch.object(app_module, "transcribe_chunk", return_value="Bot captured speech line."), \
         patch.object(app_module.gemini_client, "analyze_line", return_value={"emotion": "Neutral", "insight": "", "jargon_terms": []}), \
         patch.object(app_module.gemini_client, "generate_summary", return_value={
             "summary": "Bot meeting summary.", "key_topics": ["Bot"], "decisions": [], "action_items": [], "emotional_insights": [], "overall_sentiment": "Neutral"
         }), \
         patch.object(app_module.gemini_client, "extract_topics", return_value=["Bot"]):
        t = threading.Thread(target=bot.start, name="bot-test-thread")
        t.start()
        t.join(timeout=5)
        assert bot.leave_thread == "bot-test-thread", f"Expected leave() on bot thread, got {bot.leave_thread}"

        end_res = client.post("/api/end", json={"session_id": sid})
        assert end_res.status_code == 200

    saved_lines = app_module.db.get_transcript(sid)
    assert len(saved_lines) == 1
    assert saved_lines[0]["text"] == "Bot captured speech line."
    history = app_module.db.get_all_meetings()
    assert any(m["meeting_id"] == sid for m in history)


def test_single_bot_limit_and_disable_gpu():
    import threading
    from unittest.mock import patch
    import app as app_module
    from bot import bot_launcher
    import inspect
    from bot import meet_bot, zoom_bot, teams_bot

    for mod in (meet_bot, zoom_bot, teams_bot):
        src = inspect.getsource(mod)
        assert "--disable-gpu" in src, f"{mod.__name__} must pass --disable-gpu"
        assert "add_init_script(AUDIO_CAPTURE_INIT_SCRIPT)" in src, f"{mod.__name__} must inject capture script before goto"

    client, _, _ = _get_authed_client(app_module, "botlimit")
    blocker_event = threading.Event()

    class BlockingBot:
        def __init__(self, *args, **kwargs):
            self.status = "live"
            self.logs = []
            self.error_msg = None

        def start(self):
            blocker_event.wait(timeout=5)

        def stop(self):
            blocker_event.set()

    with patch.object(bot_launcher, "GoogleMeetBot", BlockingBot):
        res1 = client.post("/api/join", json={"url": "https://meet.google.com/one", "mode": "bot", "industry": "manufacturing"})
        assert res1.status_code == 200
        sid1 = res1.get_json()["session_id"]

        res2 = client.post("/api/join", json={"url": "https://meet.google.com/two", "mode": "bot", "industry": "manufacturing"})
        assert res2.status_code == 409, f"Expected 409 when second bot launched, got {res2.status_code}"

        client.post("/api/end", json={"session_id": sid1})


def test_diarization_pyannote4_and_failure_notice():
    import tempfile
    from unittest.mock import patch
    import speaker as speaker_mod
    from transcriber import assign_speakers
    import app as app_module

    class FakeTurn:
        def __init__(self, start, end):
            self.start = start
            self.end = end

    class FakeAnnotation:
        def itertracks(self, yield_label=False):
            return [
                (FakeTurn(0.0, 2.5), None, "SPEAKER_00"),
                (FakeTurn(2.6, 5.0), None, "SPEAKER_01"),
            ]

    class FakeDiarizeOutput:
        speaker_diarization = FakeAnnotation()

    class FakePipeline:
        def __call__(self, inputs):
            return FakeDiarizeOutput()

    with tempfile.NamedTemporaryFile(delete=False, suffix=".wav") as tf:
        temp_wav = tf.name
    sf.write(temp_wav, np.zeros(16000, dtype=np.float32), 16000)

    try:
        with patch.object(speaker_mod, "get_diarization_pipeline", return_value=FakePipeline()):
            intervals, err = speaker_mod.diarize_with_status(temp_wav)
            assert err is None
            assert len(intervals) == 2
            assert {i["speaker"] for i in intervals} == {"SPEAKER_00", "SPEAKER_01"}

        aligned = assign_speakers(
            [
                {"start": 0.1, "end": 2.0, "text": "Hello from person one.", "speaker": "Unknown"},
                {"start": 2.7, "end": 4.8, "text": "Hello from person two.", "speaker": "Unknown"},
            ],
            intervals,
            diarization_error=None,
        )
        assert [s["speaker"] for s in aligned] == ["SPEAKER_00", "SPEAKER_01"]

        # When diarization fails, speaker is Unknown (not silently Speaker 1) and final_report includes diarization_warning
        meeting_id = "sess_diar_fail_test"
        app_module.state_manager.create(meeting_id, "manufacturing", mode="upload")
        emitted = []
        with patch.object(app_module, "transcribe_file", return_value=[{"start": 0.0, "end": 2.0, "text": "Test speech.", "speaker": "Unknown"}]), \
             patch.object(app_module, "diarize_with_status", return_value=([], "Speaker diarization unavailable: HF_TOKEN is not configured.")), \
             patch.object(app_module.gemini_client, "analyze_line", return_value={"emotion": "Neutral", "insight": "", "jargon_terms": []}), \
             patch.object(app_module.gemini_client, "extract_topics", return_value=[]), \
             patch.object(app_module.gemini_client, "generate_summary", return_value={"summary": "Ok.", "key_topics": [], "decisions": [], "action_items": [], "emotional_insights": [], "overall_sentiment": "Neutral"}), \
             patch.object(app_module.socketio, "emit", side_effect=lambda ev, data, room=None: emitted.append((ev, data, room))):
            app_module.process_uploaded_file(temp_wav, "manufacturing", meeting_id)

        final_reports = [d for ev, d, _ in emitted if ev == "final_report"]
        assert len(final_reports) == 1
        assert final_reports[0]["transcript"][0]["speaker"] == "Unknown"
        assert "HF_TOKEN" in final_reports[0].get("diarization_warning", "")
    finally:
        if os.path.exists(temp_wav):
            os.remove(temp_wav)


def test_api_upload_endpoint_returns_processing():
    from unittest.mock import patch
    import app as app_module

    wav_buffer = io.BytesIO()
    sf.write(wav_buffer, np.zeros(16000, dtype=np.float32), 16000, format="WAV", subtype="PCM_16")
    wav_buffer.seek(0)

    client, _, _ = _get_authed_client(app_module, "upload")
    with patch.object(app_module, "enqueue_uploaded_file", return_value=1) as mock_enq:
        res = client.post(
            "/api/upload",
            data={"file": (wav_buffer, "test.wav"), "industry": "manufacturing"},
            content_type="multipart/form-data",
        )
        assert res.status_code == 200, res.get_data(as_text=True)
        body = res.get_json()
        assert body["status"] == "processing"
        assert body["session_id"].startswith("sess_")
        assert body["queue_position"] == 1
        assert mock_enq.call_count == 1


def test_queue_worker_order_and_behind_warning():
    import base64
    from unittest.mock import patch
    import app as app_module

    client, _, _ = _get_authed_client(app_module, "queue")
    join_res = client.post("/api/join", json={"url": "http://localhost", "mode": "mic", "industry": "manufacturing"})
    session_id = join_res.get_json()["session_id"]

    # Slow mock transcribe_chunk to test queue buildup and ordering
    processed_order = []

    def slow_transcribe(audio_bytes):
        time.sleep(0.15)
        idx = audio_bytes.decode("utf-8")
        processed_order.append(idx)
        return f"Line {idx}"

    sio_client = app_module.socketio.test_client(app_module.app, flask_test_client=client)
    sio_client.emit("join_session", {"session_id": session_id})
    sio_client.get_received()  # clear join ack

    with patch.object(app_module, "transcribe_chunk", side_effect=slow_transcribe), \
         patch.object(app_module.gemini_client, "analyze_line", return_value={"emotion": "Neutral", "insight": "", "jargon_terms": []}):
        for i in range(5):
            b64 = base64.b64encode(f"chunk_{i}".encode("utf-8")).decode("ascii")
            sio_client.emit("audio_chunk", {"session_id": session_id, "chunk": b64, "speaker": "Tester"})

        received = sio_client.get_received()
        warnings = [pkt for pkt in received if pkt["name"] == "processing_warning"]
        assert len(warnings) >= 1, "Expected processing_warning when queue exceeds threshold"

        end_res = client.post("/api/end", json={"session_id": session_id})
        assert end_res.status_code == 200
        assert processed_order == ["chunk_0", "chunk_1", "chunk_2", "chunk_3", "chunk_4"]

    sio_client.disconnect()


def test_auth_register_login_logout_and_default_email():
    import app as app_module

    client, email, password = _get_authed_client(app_module, "authflow")
    user_row = app_module.db.get_user_by_email(email)
    assert user_row is not None
    assert user_row["password_hash"] != password, "Password must be hashed with Werkzeug"

    me_res = client.get("/api/auth/me")
    assert me_res.status_code == 200
    assert me_res.get_json()["user"]["email"] == email

    # Default report email uses logged-in user's email
    join_res = client.post("/api/join", json={"url": "http://localhost", "mode": "mic", "industry": "manufacturing"})
    assert join_res.status_code == 200
    sid = join_res.get_json()["session_id"]
    assert app_module.state_manager.get(sid)["email"] == email
    assert app_module.db.get_meeting(sid)["email"] == email
    client.post("/api/end", json={"session_id": sid})

    # Logout and re-login
    assert client.post("/api/auth/logout").status_code == 200
    assert client.get("/api/auth/me").status_code == 401
    assert client.post("/api/auth/login", json={"email": email, "password": "wrong"}).status_code == 401
    assert client.post("/api/auth/login", json={"email": email, "password": password}).status_code == 200
    assert client.get("/api/auth/me").status_code == 200


def test_db_migration_preserves_existing_meetings():
    import sqlite3
    import tempfile
    from database import Database

    with tempfile.NamedTemporaryFile(delete=False, suffix=".db") as tf:
        db_file = tf.name

    try:
        conn = sqlite3.connect(db_file)
        try:
            conn.executescript("""
                CREATE TABLE meetings (
                    meeting_id TEXT PRIMARY KEY,
                    platform TEXT,
                    industry TEXT,
                    email TEXT,
                    status TEXT DEFAULT 'active',
                    created_at TEXT,
                    ended_at TEXT
                );
                CREATE TABLE transcript_lines (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    meeting_id TEXT,
                    speaker TEXT,
                    text TEXT,
                    emotion TEXT,
                    emotion_confidence REAL,
                    jargon_terms TEXT,
                    insight TEXT,
                    timestamp TEXT
                );
                INSERT INTO meetings (meeting_id, platform, industry, email, status, created_at)
                VALUES ('sess_legacy_001', 'Zoom', 'manufacturing', 'legacy@example.com', 'ended', '2026-01-01T00:00:00');
                INSERT INTO transcript_lines (meeting_id, speaker, text, emotion, timestamp)
                VALUES ('sess_legacy_001', 'Speaker 1', 'Legacy preserved line', 'Neutral', '0:05');
            """)
            conn.commit()
        finally:
            conn.close()

        migrated_db = Database(db_path=db_file)
        conn2 = sqlite3.connect(db_file)
        try:
            cols = {r[1] for r in conn2.execute("PRAGMA table_info(meetings)").fetchall()}
            assert "user_id" in cols, "Migration must add user_id column to meetings"
        finally:
            conn2.close()
        legacy_meeting = migrated_db.get_meeting("sess_legacy_001")
        assert legacy_meeting is not None
        assert legacy_meeting["platform"] == "Zoom"
        legacy_lines = migrated_db.get_transcript("sess_legacy_001")
        assert len(legacy_lines) == 1 and legacy_lines[0]["text"] == "Legacy preserved line"
    finally:
        if os.path.exists(db_file):
            os.remove(db_file)


def test_user_isolation_rest_and_socket():
    import base64
    import app as app_module

    # Unauthenticated REST and Socket.IO must be rejected
    anon_client = app_module.app.test_client()
    assert anon_client.get("/api/history").status_code == 401
    assert anon_client.get("/api/sessions/active").status_code == 401
    assert anon_client.post("/api/join", json={"mode": "mic"}).status_code == 401
    anon_sio = app_module.socketio.test_client(app_module.app)
    assert not anon_sio.is_connected(), "Unauthenticated Socket.IO client must be rejected"

    client_a, _, _ = _get_authed_client(app_module, "user_a")
    client_b, _, _ = _get_authed_client(app_module, "user_b")

    # User A creates an extension session
    join_a = client_a.post("/api/join", json={"url": "https://meet.google.com/aaa", "mode": "extension", "industry": "manufacturing"})
    assert join_a.status_code == 200
    sess_a = join_a.get_json()["session_id"]

    # User B cannot see User A's session in active/meetings/history
    assert client_b.get("/api/sessions/active").get_json()["extension_session"] is None
    assert all(m["meeting_id"] != sess_a for m in client_b.get("/api/meetings").get_json())
    assert all(m["meeting_id"] != sess_a for m in client_b.get("/api/history").get_json())

    # User B cannot read or end User A's meeting over REST
    assert client_b.get(f"/api/state/{sess_a}").status_code == 403
    assert client_b.get(f"/api/meeting/{sess_a}/transcript").status_code == 403
    assert client_b.get(f"/api/meeting/{sess_a}/summary").status_code == 403
    assert client_b.get(f"/api/bot/status/{sess_a}").status_code == 403
    assert client_b.post("/api/end", json={"session_id": sess_a}).status_code == 403
    assert app_module.state_manager.get(sess_a)["active"] is True

    # User B cannot join or stream audio into User A's Socket.IO room
    sio_b = app_module.socketio.test_client(app_module.app, flask_test_client=client_b)
    assert sio_b.is_connected()
    sio_b.emit("join_session", {"session_id": sess_a})
    sio_b.emit("join_room", {"meeting_id": sess_a})
    b64 = base64.b64encode(b"fake_audio").decode("ascii")
    sio_b.emit("audio_chunk", {"session_id": sess_a, "chunk": b64})
    pkts_b = sio_b.get_received()
    assert not any(p["name"] == "session_joined" for p in pkts_b), "User B must not join User A's socket room"
    assert sum(1 for p in pkts_b if p["name"] == "auth_error") == 3
    sio_b.disconnect()

    # User A can end their own session cleanly
    assert client_a.post("/api/end", json={"session_id": sess_a}).status_code == 200


def test_extension_revocable_token():
    import app as app_module

    client, email, password = _get_authed_client(app_module, "extuser")
    tok_res = client.post("/api/auth/extension-token", json={"email": email, "password": password})
    assert tok_res.status_code == 200
    token = tok_res.get_json()["token"]
    assert token and token != password

    # Separate client using Bearer token (no cookies)
    ext_http = app_module.app.test_client()
    assert ext_http.get("/api/sessions/active", headers={"Authorization": f"Bearer {token}"}).status_code == 200

    # Socket.IO auth with Bearer token
    ext_sio = app_module.socketio.test_client(app_module.app, auth={"token": token})
    assert ext_sio.is_connected()
    ext_sio.disconnect()

    # Revoke token -> REST and Socket.IO reject it immediately
    rev_res = ext_http.post("/api/auth/revoke-token", headers={"Authorization": f"Bearer {token}"}, json={"token": token})
    assert rev_res.status_code == 200
    assert ext_http.get("/api/sessions/active", headers={"Authorization": f"Bearer {token}"}).status_code == 401
    revoked_sio = app_module.socketio.test_client(app_module.app, auth={"token": token})
    assert not revoked_sio.is_connected()

def test_analyze_line():
    text = "We need to calculate the OEE of our assembly line to identify bottlenecks."
    speaker = "Speaker 1"
    industry = "Manufacturing"

    result = analyze_line(text, speaker, industry)
    print(f"    Analyze line output: {result}")
    
    assert isinstance(result, dict), "analyze_line must return a dict"
    for key in ["emotion", "emotion_confidence", "jargon_terms", "insight"]:
        assert key in result, f"Missing key '{key}' in analyze_line output"

def test_scan_for_jargon():
    text = "Let's check the OEE stats and see the Kanban board."
    industry = "Manufacturing"

    matches = scan_for_jargon(text, industry)
    print(f"    Scan for jargon matches: {matches}")
    
    assert isinstance(matches, list), "scan_for_jargon must return a list"
    assert len(matches) > 0, "Should have detected Jargon terms"
    terms = [m["term"].upper() for m in matches]
    assert "OEE" in terms, "Should match term 'OEE'"
    assert "KANBAN" in terms, "Should match term 'Kanban'"

def test_generate_summary():
    transcript = "Speaker 1: Welcome everyone. Speaker 2: We need to increase our OEE immediately. Speaker 1: Agreed, let's assign that to John."
    emotions = [
        {"speaker": "Speaker 1", "emotion": "Positive"},
        {"speaker": "Speaker 2", "emotion": "Neutral"},
        {"speaker": "Speaker 1", "emotion": "Enthusiastic"}
    ]
    industry = "Manufacturing"

    result = generate_summary(transcript, emotions, industry)
    print(f"    Generate summary output: {result}")

    assert isinstance(result, dict), "generate_summary must return a dict"
    for key in ["summary", "key_topics", "decisions", "action_items", "emotional_insights", "overall_sentiment"]:
        assert key in result, f"Missing key '{key}' in generate_summary output"


def test_speaker_stats_roles_and_suggest():
    from unittest.mock import patch
    import app as app_module

    client_a, _, _ = _get_authed_client(app_module, "role_a")
    client_b, _, _ = _get_authed_client(app_module, "role_b")

    res_join = client_a.post("/api/join", json={"mode": "extension", "platform": "Meet", "industry": "Manufacturing"})
    assert res_join.status_code == 200
    meeting_id = res_join.get_json()["session_id"]

    lines = [
        ("Speaker 1", "We offer enterprise predictive maintenance for CNC lines.", "Positive", "Value pitch"),
        ("Speaker 2", "The quote feels high compared to our budget.", "Hesitant", "Customer hesitated on pricing"),
        ("Speaker 1", "We can split milestones across Q3 and Q4.", "Enthusiastic", "Proposed phased rollout"),
    ]
    with patch("app.transcribe_chunk") as mock_tr, \
         patch("app.gemini_client.analyze_line") as mock_al, \
         patch("app.gemini_client.extract_topics", return_value=["Pricing"]), \
         patch("app.emotion_analyzer.analyze_text_emotion", return_value=None):
        for speaker, text, emo, insight in lines:
            mock_tr.return_value = text
            mock_al.return_value = {
                "emotion": emo,
                "emotion_confidence": 0.9,
                "jargon_terms": [],
                "insight": insight,
                "llm_used": True,
            }
            app_module.process_audio(meeting_id, b"audio-bytes", speaker=speaker)

    state = app_module.state_manager.get(meeting_id)
    stats = app_module.compute_speaker_stats(state["transcript"], state.get("speaker_roles"))
    assert len(stats) == 2
    by_speaker = {s["speaker"]: s for s in stats}
    assert by_speaker["Speaker 1"]["line_count"] == 2
    assert by_speaker["Speaker 1"]["talk_time_sec"] == 10.0
    assert by_speaker["Speaker 2"]["line_count"] == 1
    assert by_speaker["Speaker 2"]["talk_time_sec"] == 5.0
    assert abs(by_speaker["Speaker 1"]["share_pct"] - 66.7) < 0.2
    assert abs(by_speaker["Speaker 2"]["share_pct"] - 33.3) < 0.2
    assert by_speaker["Speaker 1"]["emotion_trend"] == ["Positive", "Enthusiastic"]

    # User B cannot update or suggest roles for User A's meeting
    assert client_b.post(f"/api/meeting/{meeting_id}/roles", json={"roles": {"Speaker 1": "Sales"}}).status_code == 403
    assert client_b.post(f"/api/meeting/{meeting_id}/roles/suggest").status_code == 403

    # Invalid role rejected
    bad_role = client_a.post(f"/api/meeting/{meeting_id}/roles", json={"roles": {"Speaker 1": "CEO"}})
    assert bad_role.status_code == 400

    # Suggest roles via mocked LLM helper
    with patch("app.gemini_client.suggest_speaker_roles", return_value={"Speaker 1": "Sales", "Speaker 2": "Client"}):
        sug_res = client_a.post(f"/api/meeting/{meeting_id}/roles/suggest")
        assert sug_res.status_code == 200
        sug_data = sug_res.get_json()
        assert sug_data["suggested_roles"] == {"Speaker 1": "Sales", "Speaker 2": "Client"}
        assert sug_data["speaker_roles"] == {"Speaker 1": "Sales", "Speaker 2": "Client"}

    # User edits role manually
    edit_res = client_a.post(f"/api/meeting/{meeting_id}/roles", json={"roles": {"Speaker 1": "Other", "Speaker 2": "Client"}})
    assert edit_res.status_code == 200
    edit_data = edit_res.get_json()
    assert edit_data["speaker_roles"] == {"Speaker 1": "Other", "Speaker 2": "Client"}
    assert app_module.db.get_speaker_roles(meeting_id) == {"Speaker 1": "Other", "Speaker 2": "Client"}


def test_structured_report_parity_utc_and_escaping():
    from datetime import datetime
    from unittest.mock import patch
    import app as app_module
    import email_sender

    client, _, _ = _get_authed_client(app_module, "parity")
    res_join = client.post("/api/join", json={"mode": "extension", "platform": "Zoom", "industry": "Manufacturing"})
    assert res_join.status_code == 200
    meeting_id = res_join.get_json()["session_id"]

    xss_speaker = 'Mallory <script>alert(1)</script>'
    xss_insight = 'Hesitated <img src=x onerror=alert(2)>'
    with patch("app.transcribe_chunk", return_value="Check OEE on CNC <script>bad()</script>"), \
         patch("app.gemini_client.analyze_line", return_value={
             "emotion": "Hesitant",
             "emotion_confidence": 0.88,
             "jargon_terms": [{"term": "OEE", "plain_english": "<script>xss</script>Overall Equipment Effectiveness"}],
             "insight": xss_insight,
         }), \
         patch("app.gemini_client.extract_topics", return_value=["Topic <script>t</script>"]):
        app_module.process_audio(meeting_id, b"audio-bytes", speaker=xss_speaker)

    structured_summary = {
        "summary": "Reviewed <script>alert(3)</script> production quote.",
        "key_topics": ["CNC Pricing", "Lead Time"],
        "decisions": ["Approve pilot & review <b>budget</b>"],
        "action_items": [{"owner": "Alice <script>x</script>", "task": "Send revised quote", "deadline": "Friday"}],
        "emotional_insights": "Customer paused <script>bad</script> at cost.",
        "overall_sentiment": "Hesitant",
    }

    with patch("app.gemini_client.generate_summary", return_value=structured_summary), \
         patch("app.gemini_client.suggest_speaker_roles", return_value={}), \
         patch("app.email_sender.send_meeting_report", return_value=True) as mock_send:
        end_res = client.post("/api/end", json={"session_id": meeting_id})
        assert end_res.status_code == 200
        end_data = end_res.get_json()
        assert mock_send.called, "Extension session must send email report on end when email is configured"

    sum_res = client.get(f"/api/meeting/{meeting_id}/summary")
    assert sum_res.status_code == 200
    hist_data = sum_res.get_json()

    for field in ["summary", "key_topics", "decisions", "action_items", "emotional_insights", "overall_sentiment"]:
        assert end_data[field] == structured_summary[field]
        assert hist_data[field] == structured_summary[field]

    assert len(end_data["speaker_stats"]) == 1
    assert hist_data["speaker_stats"] == end_data["speaker_stats"]

    # UTC timezone-aware timestamps check
    meeting_row = app_module.db.get_meeting(meeting_id)
    assert datetime.fromisoformat(meeting_row["created_at"]).tzinfo is not None
    assert datetime.fromisoformat(meeting_row["ended_at"]).tzinfo is not None

    # Email HTML escaping & parity check
    email_html = email_sender.build_meeting_report_html(end_data)
    assert "<script>" not in email_html
    assert "<img " not in email_html
    assert "&lt;script&gt;alert(3)&lt;/script&gt;" in email_html
    assert "CNC Pricing" in email_html
    assert "Approve pilot" in email_html
    assert "Send revised quote" in email_html
    assert "Hesitant" in email_html


def test_topic_update_every_3_lines_and_upload_email():
    import tempfile
    from unittest.mock import patch
    import app as app_module

    client, user_email, _ = _get_authed_client(app_module, "topics")
    res_join = client.post("/api/join", json={"mode": "mic", "platform": "Mic", "industry": "Manufacturing"})
    assert res_join.status_code == 200
    meeting_id = res_join.get_json()["session_id"]

    with patch("app.transcribe_chunk", side_effect=[f"Sentence number {i}" for i in range(1, 7)]), \
         patch("app.gemini_client.analyze_line", return_value={"emotion": "Neutral", "emotion_confidence": 0.8, "jargon_terms": [], "insight": "Note"}), \
         patch("app.gemini_client.extract_topics", return_value=["Topic A", "Topic B"]) as mock_topics:
        for i in range(1, 7):
            app_module.process_audio(meeting_id, b"audio-bytes", speaker="Speaker 1")
        # Line 1, line 3, line 6 => 3 calls for 6 lines (every 3 lines, not once per line and not every 10)
        assert mock_topics.call_count == 3, f"Expected 3 topic updates across 6 lines, got {mock_topics.call_count}"

    # Verify upload session sends email report when email is provided
    upload_id = "upload-email-test-1"
    user_row = app_module.db.get_user_by_email(user_email)
    app_module.state_manager.create(upload_id, industry="Manufacturing", email=user_email, mode="upload", user_id=user_row["id"])
    app_module.db.save_meeting(upload_id, platform="Audio Upload", industry="Manufacturing", email=user_email, user_id=user_row["id"])

    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
        tmp_path = tf.name
    sf.write(tmp_path, np.zeros(16000, dtype=np.float32), 16000)

    with patch("app.transcribe_file", return_value=[{"start": 0.0, "end": 4.0, "text": "Final pricing looks approved."}]), \
         patch("app.diarize_with_status", return_value=([{"start": 0.0, "end": 4.0, "speaker": "Speaker 1"}], None)), \
         patch("app.assign_speakers", return_value=[{"start": 0.0, "end": 4.0, "speaker": "Speaker 1", "text": "Final pricing looks approved."}]), \
         patch("app.gemini_client.analyze_line", return_value={"emotion": "Positive", "emotion_confidence": 0.9, "jargon_terms": [], "insight": "Approved"}), \
         patch("app.gemini_client.extract_topics", return_value=["Pricing"]), \
         patch("app.gemini_client.generate_summary", return_value={
             "summary": "Approved pricing.",
             "key_topics": ["Pricing"],
             "decisions": ["Approved"],
             "action_items": [{"owner": "Sales", "task": "Send invoice", "deadline": "Monday"}],
             "emotional_insights": "Positive",
             "overall_sentiment": "Positive",
         }), \
         patch("app.gemini_client.suggest_speaker_roles", return_value={}), \
         patch("app.email_sender.send_meeting_report", return_value=True) as mock_upload_email:
        app_module.process_uploaded_file(tmp_path, "Manufacturing", upload_id)
        time.sleep(0.15)
        assert mock_upload_email.called, "Uploaded audio session must send email report when recipient is configured"
        assert mock_upload_email.call_args[0][0] == user_email


def test_hf_emotion_models_and_label_mapping():
    import emotion_analyzer

    # 1. Verify label mapping tables
    assert emotion_analyzer.map_audio_label("HAP") == "Positive"
    assert emotion_analyzer.map_audio_label("ANG") == "Negative"
    assert emotion_analyzer.map_audio_label("SAD") == "Negative"
    assert emotion_analyzer.map_audio_label("FEA") == "Negative"
    assert emotion_analyzer.map_audio_label("DIS") == "Negative"
    assert emotion_analyzer.map_audio_label("NEU") == "Neutral"
    assert emotion_analyzer.map_audio_label("CAL") == "Neutral"
    assert emotion_analyzer.map_audio_label("SUR") == "Neutral"

    assert emotion_analyzer.map_text_label("confusion") == "Confused"
    assert emotion_analyzer.map_text_label("nervousness") == "Hesitant"
    assert emotion_analyzer.map_text_label("embarrassment") == "Hesitant"
    assert emotion_analyzer.map_text_label("excitement") == "Enthusiastic"
    assert emotion_analyzer.map_text_label("joy") == "Positive"
    assert emotion_analyzer.map_text_label("anger") == "Negative"
    assert emotion_analyzer.map_text_label("neutral") == "Neutral"

    # 2. Unsupported audio labels (Confused, Hesitant, Enthusiastic) explicitly defer to text
    for unsupported in ("Confused", "Hesitant", "Enthusiastic"):
        combined = emotion_analyzer.combine_emotions(
            {"emotion": "Neutral", "confidence": 0.72, "raw_label": "NEU"},
            {"emotion": unsupported, "confidence": 0.64, "raw_label": "confusion"},
        )
        assert combined["emotion"] == unsupported
        assert combined["emotion_confidence"] == 0.64
        assert combined["emotion_source"] == "text_only_audio_unsupported"
        assert "does not output" in combined["note"]

    # 3. Never invent confidence scores when models didn't run
    empty_res = emotion_analyzer.combine_emotions(None, None)
    assert empty_res["emotion"] == "Neutral"
    assert empty_res["emotion_confidence"] is None
    assert empty_res["emotion_source"] == "unavailable"

    # 4. Real CPU ONNX inference (if cached on disk)
    confused_res = emotion_analyzer.analyze_text_emotion("I am completely confused about this invoice total.")
    assert confused_res is not None
    assert confused_res["emotion"] == "Confused", f"Expected Confused, got {confused_res}"
    assert 0.0 < confused_res["confidence"] <= 1.0

    # Real 5-second speech clip emotion inference
    clip_path = os.path.join(
        r"C:\Users\HP\.gemini\antigravity\brain\1833ddd0-8fc1-4a20-a3b3-8e05bc0d1ec6\scratch",
        "clip_5s.webm",
    )
    if os.path.exists(clip_path):
        import transcriber
        t0 = time.time()
        arr = transcriber.decode_chunk_to_16k_mono(open(clip_path, "rb").read())
        audio_res = emotion_analyzer.analyze_audio_emotion(arr)
        elapsed = time.time() - t0
        assert audio_res is not None
        assert audio_res["emotion"] in ("Positive", "Negative", "Neutral")
        assert 0.0 < audio_res["confidence"] <= 1.0
        assert elapsed < 4.5, f"5s audio emotion took too long: {elapsed:.2f}s"


def test_json_glossaries_and_custom_crud_live_scan():
    from unittest.mock import patch
    import app as app_module
    import knowledge_base

    # 1. All 3 vertical JSON files loaded and expanded
    knowledge_base.reload_glossaries()
    for ind in ("manufacturing", "construction", "financial_services"):
        terms = knowledge_base.get_all_terms(ind)
        assert len(terms) >= 25, f"Expected expanded glossary >= 25 terms for {ind}, got {len(terms)}"
    assert knowledge_base.lookup("MTBF", "manufacturing") is not None
    assert knowledge_base.lookup("BIM", "construction") is not None
    assert knowledge_base.lookup("AML", "financial services") is not None

    # 2. User-scoped CRUD + ownership isolation + live scan usage
    client_a, _, _ = _get_authed_client(app_module, "gloss_a")
    client_b, _, _ = _get_authed_client(app_module, "gloss_b")

    res_list = client_a.get("/api/glossary?industry=manufacturing")
    assert res_list.status_code == 200
    assert len(res_list.get_json()["terms"]) >= 25

    res_add = client_a.post("/api/glossary", json={
        "industry": "manufacturing",
        "term": "VibeMetric",
        "full_form": "Vibration Efficiency Metric",
        "plain_english": "Measures real-time spindle vibration health on CNC machines.",
    })
    assert res_add.status_code == 201
    term_id = res_add.get_json()["term"]["id"]

    # Duplicate rejected
    res_dup = client_a.post("/api/glossary", json={
        "industry": "manufacturing",
        "term": "vibemetric",
        "plain_english": "Duplicate test",
    })
    assert res_dup.status_code == 409

    # User B cannot edit or delete User A's term
    assert client_b.put(f"/api/glossary/{term_id}", json={"plain_english": "Hijack"}).status_code == 403
    assert client_b.delete(f"/api/glossary/{term_id}").status_code == 403

    # User A edits custom term -> live transcript line automatically picks it up
    res_edit = client_a.put(f"/api/glossary/{term_id}", json={
        "plain_english": "Updated spindle vibration health KPI."
    })
    assert res_edit.status_code == 200

    res_join = client_a.post("/api/join", json={"mode": "mic", "platform": "Mic", "industry": "manufacturing"})
    assert res_join.status_code == 200
    meeting_id = res_join.get_json()["session_id"]

    with patch("app.transcribe_chunk", return_value="Check the VibeMetric reading before shift change."), \
         patch("app.gemini_client.call_llm", side_effect=RuntimeError("No LLM")):
        line = app_module.process_audio(meeting_id, b"audio-bytes", speaker="You")
        assert line is not None
        terms_detected = [jt["term"] for jt in line["jargon_terms"]]
        assert "VibeMetric" in terms_detected, f"Expected custom term VibeMetric in {line['jargon_terms']}"
        assert any("Updated spindle vibration health KPI." in jt["plain_english"] for jt in line["jargon_terms"])

    db_lines = app_module.db.get_transcript(meeting_id)
    assert any(jt["term"] == "VibeMetric" for jt in db_lines[0]["jargon_terms"])

    assert client_a.delete(f"/api/glossary/{term_id}").status_code == 200
    assert client_a.delete(f"/api/glossary/{term_id}").status_code == 404


def test_phase7_security_upload_and_session_eviction():
    from unittest.mock import patch
    import app as app_module

    # 1. CORS restricted to configured origins (no wildcard '*')
    assert app_module.Config.CORS_ORIGINS != ["*"]
    assert "http://localhost:5000" in app_module.Config.CORS_ORIGINS

    # 2. Disallowed upload extension rejected with 400
    client, _, _ = _get_authed_client(app_module, "sec")
    bad_up = client.post(
        "/api/upload",
        data={"file": (io.BytesIO(b"not-audio"), "../../evil.exe"), "industry": "manufacturing"},
        content_type="multipart/form-data",
    )
    assert bad_up.status_code == 400

    # 3. Finished session evicted from in-memory state_manager after /api/end
    res_join = client.post("/api/join", json={"mode": "mic", "platform": "Mic", "industry": "manufacturing"})
    assert res_join.status_code == 200
    sid = res_join.get_json()["session_id"]
    assert app_module.state_manager.get(sid) is not None

    with patch("app.transcribe_chunk", return_value="Check OEE today."), \
         patch("app.gemini_client.call_llm", side_effect=RuntimeError("Mocked offline")):
        app_module.process_audio(sid, b"audio-bytes", speaker="You")

    with patch("app.gemini_client.generate_summary", return_value={
        "summary": "Checked OEE.",
        "key_topics": ["OEE"],
        "decisions": [],
        "action_items": [],
        "emotional_insights": [],
        "overall_sentiment": "Neutral",
    }), patch("app.gemini_client.suggest_speaker_roles", return_value={}), \
       patch("app.email_sender.send_meeting_report", return_value=True):
        end_res = client.post("/api/end", json={"session_id": sid})
        assert end_res.status_code == 200
        assert end_res.get_json()["status"] == "success"

    assert app_module.state_manager.get(sid) is None, "Finished session must be evicted from memory"


if __name__ == "__main__":
    print("==================================================")
    print("VibeNote AI Pipeline - Final Integration Testing")
    print("==================================================")
    
    tests = [
        ("CPU-only & SocketIO threading test", test_cpu_only_and_socketio_threading),
        ("Phase 7 security, upload validation & session eviction test", test_phase7_security_upload_and_session_eviction),
        ("Auth register/login/logout & default email test", test_auth_register_login_logout_and_default_email),
        ("DB migration preserves existing meetings test", test_db_migration_preserves_existing_meetings),
        ("User isolation (REST & Socket.IO) test", test_user_isolation_rest_and_socket),
        ("Extension revocable token test", test_extension_revocable_token),
        ("HF emotion models, label mapping & no fake confidence test", test_hf_emotion_models_and_label_mapping),
        ("JSON glossaries & custom CRUD live scan test", test_json_glossaries_and_custom_crud_live_scan),
        ("Speaker stats, roles & LLM suggest test", test_speaker_stats_roles_and_suggest),
        ("Structured report parity, UTC & HTML escaping test", test_structured_report_parity_utc_and_escaping),
        ("Topic updates every 3 lines & upload email test", test_topic_update_every_3_lines_and_upload_email),
        ("Frontend served at / & /api/health test", test_frontend_served_and_health_endpoint),
        ("Shared active sessions & idempotent /api/end test", test_shared_active_sessions_and_idempotent_end),
        ("Join mode validation & bot guard test", test_join_mode_validation_and_bot_guard),
        ("Silent session no-fake-data test", test_silent_session_no_fake_data),
        ("Silent upload no-speech report test", test_silent_upload_emits_no_speech_report),
        ("Bot process_audio & history persistence test", test_bot_process_audio_saves_to_history),
        ("Single-bot limit & --disable-gpu test", test_single_bot_limit_and_disable_gpu),
        ("Pyannote 4.x diarization & failure notice test", test_diarization_pyannote4_and_failure_notice),
        ("API upload endpoint test", test_api_upload_endpoint_returns_processing),
        ("Per-session queue order & behind warning test", test_queue_worker_order_and_behind_warning),
        ("Whisper transcribe_chunk test", test_transcribe_chunk),
        ("Gemini analyze_line test", test_analyze_line),
        ("Knowledge Base scan_for_jargon test", test_scan_for_jargon),
        ("Gemini generate_summary test", test_generate_summary)
    ]
    
    all_pass = True
    for name, func in tests:
        success = run_test(name, func)
        if not success:
            all_pass = False
            
    print("==================================================")
    if all_pass:
        print("ALL TESTS PASSED SUCCESSFULLY! [SUCCESS]")
        sys.exit(0)
    else:
        print("SOME TESTS FAILED! [FAILURE]")
        sys.exit(1)
