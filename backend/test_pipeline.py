import os
import sys
import time
import io
import soundfile as sf
import numpy as np

# Add backend directory to system path
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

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
    assert "/api/sessions/active" in html

    res_health = client.get("/api/health")
    assert res_health.status_code == 200
    health = res_health.get_json()
    assert health["status"] == "online"
    assert health["engine"] == "Flask + Flask-SocketIO (threading)"


def test_shared_active_sessions_and_idempotent_end():
    from unittest.mock import patch
    import app as app_module

    client = app_module.app.test_client()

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
        assert end_2.get_json() == end_1.get_json()
        assert mock_sum.call_count == 1

    # Clean up mic session
    client.post("/api/end", json={"session_id": mic_sid})


def test_join_mode_validation_and_bot_guard():
    from unittest.mock import patch
    import app as app_module

    client = app_module.app.test_client()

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

    client = app_module.app.test_client()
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
         patch.object(app_module, "diarize", return_value=[]), \
         patch.object(app_module.gemini_client, "generate_summary") as mock_summary, \
         patch.object(app_module.socketio, "emit", side_effect=lambda ev, data, room=None: emitted.append((ev, data, room))):
        app_module.process_uploaded_file(temp_path, "manufacturing", meeting_id)

    assert mock_summary.call_count == 0
    final_events = [d for ev, d, _r in emitted if ev == "final_report"]
    assert len(final_events) == 1
    assert final_events[0]["status"] == "no_speech"
    assert final_events[0]["message"] == "No speech detected"
    assert final_events[0]["transcript"] == []


def test_api_upload_endpoint_returns_processing():
    from unittest.mock import patch
    import app as app_module

    wav_buffer = io.BytesIO()
    sf.write(wav_buffer, np.zeros(16000, dtype=np.float32), 16000, format="WAV", subtype="PCM_16")
    wav_buffer.seek(0)

    client = app_module.app.test_client()
    with patch.object(app_module, "process_uploaded_file") as mock_proc:
        res = client.post(
            "/api/upload",
            data={"file": (wav_buffer, "test.wav"), "industry": "manufacturing"},
            content_type="multipart/form-data",
        )
        assert res.status_code == 200, res.get_data(as_text=True)
        body = res.get_json()
        assert body["status"] == "processing"
        assert body["session_id"].startswith("sess_")
        assert mock_proc.call_count == 1


def test_queue_worker_order_and_behind_warning():
    import base64
    from unittest.mock import patch
    import app as app_module

    join_res = app_module.app.test_client().post("/api/join", json={"url": "http://localhost", "mode": "mic", "industry": "manufacturing"})
    session_id = join_res.get_json()["session_id"]

    # Slow mock transcribe_chunk to test queue buildup and ordering
    processed_order = []

    def slow_transcribe(audio_bytes):
        time.sleep(0.15)
        idx = audio_bytes.decode("utf-8")
        processed_order.append(idx)
        return f"Line {idx}"

    sio_client = app_module.socketio.test_client(app_module.app)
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

        end_res = app_module.app.test_client().post("/api/end", json={"session_id": session_id})
        assert end_res.status_code == 200
        assert processed_order == ["chunk_0", "chunk_1", "chunk_2", "chunk_3", "chunk_4"]

    sio_client.disconnect()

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

if __name__ == "__main__":
    print("==================================================")
    print("VibeNote AI Pipeline - Final Integration Testing")
    print("==================================================")
    
    tests = [
        ("CPU-only & SocketIO threading test", test_cpu_only_and_socketio_threading),
        ("Frontend served at / & /api/health test", test_frontend_served_and_health_endpoint),
        ("Shared active sessions & idempotent /api/end test", test_shared_active_sessions_and_idempotent_end),
        ("Join mode validation & bot guard test", test_join_mode_validation_and_bot_guard),
        ("Silent session no-fake-data test", test_silent_session_no_fake_data),
        ("Silent upload no-speech report test", test_silent_upload_emits_no_speech_report),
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
