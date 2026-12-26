import os
import sys
import uuid
import json
import time
import queue
import base64
import tempfile
import threading
from datetime import datetime, timezone
from flask import Flask, request, jsonify, send_from_directory
from flask_login import (
    LoginManager,
    UserMixin,
    current_user,
    login_required,
    login_user,
    logout_user,
)
from flask_socketio import SocketIO, emit, join_room, leave_room
from flask_cors import CORS
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename
from werkzeug.exceptions import RequestEntityTooLarge

from config import Config
from transcriber import (
    transcribe_chunk,
    transcribe_file,
    assign_speakers,
    load_models_at_startup,
    decode_chunk_to_16k_mono,
    decode_file_to_16k_mono,
)
from speaker import diarize, diarize_with_status
import emotion_analyzer
import gemini_client
import knowledge_base
from bot import bot_launcher
import email_sender
from database import db

FRONTEND_DIR = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "frontend"))

# Create Flask app and configure SocketIO (threading mode so background threads can emit cleanly)
app = Flask(__name__, static_folder=FRONTEND_DIR, static_url_path="")
app.config.from_object(Config)
CORS(app, resources={r"/*": {"origins": Config.CORS_ORIGINS}}, supports_credentials=True)
socketio = SocketIO(app, cors_allowed_origins=Config.CORS_ORIGINS, async_mode="threading")


@app.errorhandler(RequestEntityTooLarge)
def handle_file_too_large(e):
    return jsonify({"status": "error", "message": "Uploaded file exceeds maximum allowed size."}), 413

login_manager = LoginManager()
login_manager.init_app(app)


class User(UserMixin):
    def __init__(self, user_row: dict):
        self.id = int(user_row["id"])
        self.email = user_row["email"]
        self.name = user_row.get("name")

    def to_dict(self) -> dict:
        return {"id": self.id, "email": self.email, "name": self.name}


def _extract_bearer_token(req) -> str | None:
    auth_header = req.headers.get("Authorization", "")
    if auth_header.lower().startswith("bearer "):
        return auth_header[7:].strip()
    return req.headers.get("X-Auth-Token") or req.args.get("token")


@login_manager.user_loader
def load_user(user_id: str):
    try:
        row = db.get_user_by_id(int(user_id))
        return User(row) if row else None
    except Exception:
        return None


@login_manager.request_loader
def load_user_from_request(req):
    token = _extract_bearer_token(req)
    if not token:
        return None
    row = db.get_user_by_token(token)
    return User(row) if row else None


@login_manager.unauthorized_handler
def unauthorized_api():
    return jsonify({"status": "error", "message": "Authentication required."}), 401

VALID_JOIN_MODES = ("extension", "mic", "bot")
VALID_SPEAKER_ROLES = ("Sales", "Client", "Other")
TOPIC_UPDATE_INTERVAL = 3

# Create upload folder if it doesn't exist
os.makedirs(Config.UPLOAD_FOLDER, exist_ok=True)


class MeetingStateManager:
    def __init__(self):
        self._meetings = {}          # meeting_id → state dict
        self._lock = threading.Lock()

    def create(self, meeting_id: str, industry: str, email: str = None, mode: str = "extension", user_id: int | None = None) -> dict:
        """Create new isolated state for a meeting"""
        state = {
            "meeting_id": meeting_id,
            "user_id": user_id,
            "industry": industry,
            "email": email,
            "mode": mode,
            "active": True,
            "ended": False,
            "final_report": None,
            "transcript": [],
            "emotions": [],
            "topics": [],
            "speaker_roles": {},
            "suggested_roles": {},
            "has_real_speech": False,
            "start_time": time.time(),
            "platform": None,
            "created_at": datetime.now(timezone.utc).isoformat()
        }
        with self._lock:
            self._meetings[meeting_id] = state
        return state

    def get(self, meeting_id: str) -> dict | None:
        with self._lock:
            return self._meetings.get(meeting_id)

    def update(self, meeting_id: str, key: str, value):
        with self._lock:
            if meeting_id in self._meetings:
                self._meetings[meeting_id][key] = value

    def append(self, meeting_id: str, key: str, item):
        with self._lock:
            if meeting_id in self._meetings:
                self._meetings[meeting_id][key].append(item)

    def end(self, meeting_id: str):
        with self._lock:
            if meeting_id in self._meetings:
                self._meetings[meeting_id]["active"] = False

    def delete(self, meeting_id: str):
        with self._lock:
            self._meetings.pop(meeting_id, None)

    def list_active(self) -> list[str]:
        with self._lock:
            return [mid for mid, s in self._meetings.items() if s["active"]]

    def get_all_active_details(self, user_id: int | None = None) -> list[dict]:
        with self._lock:
            active_meetings = []
            for mid, s in self._meetings.items():
                if not s.get("active"):
                    continue
                if user_id is not None and s.get("user_id") != user_id:
                    continue
                active_meetings.append({
                    "meeting_id": mid,
                    "session_id": mid,
                    "user_id": s.get("user_id"),
                    "mode": s.get("mode", "extension"),
                    "platform": s.get("platform", "Unknown"),
                    "industry": s.get("industry", "Manufacturing"),
                    "transcript_count": len(s.get("transcript", [])),
                    "created_at": s.get("created_at")
                })
            return active_meetings

    def claim_end(self, meeting_id: str) -> tuple[bool, dict | None]:
        """Atomically marks a session as ending. Returns (should_finalize, cached_final_report)."""
        with self._lock:
            state = self._meetings.get(meeting_id)
            if not state:
                return False, None
            if state.get("ended"):
                return False, state.get("final_report")
            state["active"] = False
            state["ended"] = True
            return True, None


# Single global instance
state_manager = MeetingStateManager()

# Per-session transcription queues and worker threads (preserves chunk order without blocking socket handler)
_session_queues: dict[str, queue.Queue] = {}
_session_workers: dict[str, threading.Thread] = {}
_queue_lock = threading.Lock()

# Single-file upload queue so heavy transcription + diarization runs one file at a time on CPU
_upload_queue: queue.Queue = queue.Queue()
_upload_worker_started = False
_upload_lock = threading.Lock()


def compute_speaker_stats(
    transcript: list[dict],
    speaker_roles: dict | None = None,
    suggested_roles: dict | None = None,
) -> list[dict]:
    """Computes talk time, line count, share %, emotion trend, and role per speaker."""
    if not transcript:
        return []

    roles = speaker_roles or {}
    suggestions = suggested_roles or {}
    stats_map: dict[str, dict] = {}
    order: list[str] = []

    for line in transcript:
        spk = (line.get("speaker") or "Unknown").strip() or "Unknown"
        if spk not in stats_map:
            order.append(spk)
            stats_map[spk] = {
                "speaker": spk,
                "line_count": 0,
                "talk_time_sec": 0.0,
                "emotion_counts": {},
                "emotion_trend": [],
            }
        entry = stats_map[spk]
        entry["line_count"] += 1
        dur = float(line.get("duration_sec") or 0.0)
        entry["talk_time_sec"] += dur if dur > 0 else 5.0
        emo = line.get("emotion") or "Neutral"
        entry["emotion_counts"][emo] = entry["emotion_counts"].get(emo, 0) + 1
        entry["emotion_trend"].append(emo)

    total_talk = sum(s["talk_time_sec"] for s in stats_map.values())
    total_lines = sum(s["line_count"] for s in stats_map.values())

    result = []
    for spk in order:
        s = stats_map[spk]
        if total_talk > 0:
            share_pct = round((s["talk_time_sec"] / total_talk) * 100, 1)
        elif total_lines > 0:
            share_pct = round((s["line_count"] / total_lines) * 100, 1)
        else:
            share_pct = 0.0

        dominant_emo = max(s["emotion_counts"], key=s["emotion_counts"].get) if s["emotion_counts"] else "Neutral"
        suggested = suggestions.get(spk, "Other")
        role = roles.get(spk) or suggested
        result.append({
            "speaker": spk,
            "role": role,
            "suggested_role": suggested,
            "line_count": s["line_count"],
            "talk_time_sec": round(s["talk_time_sec"], 1),
            "share_pct": share_pct,
            "dominant_emotion": dominant_emo,
            "emotion_trend": s["emotion_trend"][-10:],
        })
    return result


def _analyze_line_with_emotion(
    state: dict | None,
    text: str,
    speaker: str,
    industry: str,
    audio_16k=None,
) -> tuple[dict, dict]:
    """
    Combines local CPU Hugging Face speech + text emotion models with jargon scanning
    (including the meeting owner's custom glossary) and LLM insight extraction.
    """
    user_id = state.get("user_id") if state else None
    custom_terms = db.list_custom_glossary_terms(user_id, industry) if user_id else None

    analysis = gemini_client.analyze_line(text, speaker, industry, custom_terms=custom_terms)
    audio_emo = emotion_analyzer.analyze_audio_emotion(audio_16k)
    text_emo = emotion_analyzer.analyze_text_emotion(text)

    llm_emo = analysis.get("emotion") if analysis.get("llm_used") else None
    llm_conf = analysis.get("emotion_confidence") if analysis.get("llm_used") else None
    combined = emotion_analyzer.combine_emotions(
        audio_emo,
        text_emo,
        llm_emotion=llm_emo,
        llm_confidence=llm_conf,
    )
    return combined, analysis


def process_audio(session_id: str, audio_bytes: bytes, speaker: str = "Speaker") -> dict | None:
    """
    Shared audio processing pipeline for mic, extension, and meeting bot audio:
    transcribes, runs HF voice+text emotion and jargon analysis, updates state, saves to DB, and emits SocketIO events.
    """
    state = state_manager.get(session_id)
    if not state or not audio_bytes:
        return None

    real_text = transcribe_chunk(audio_bytes)
    if not real_text:
        return None

    state_manager.update(session_id, "has_real_speech", True)
    elapsed_sec = int(time.time() - state.get("start_time", time.time()))
    min_part = elapsed_sec // 60
    sec_part = elapsed_sec % 60
    timestamp = f"{min_part}:{sec_part:02d}"

    audio_16k = (
        decode_chunk_to_16k_mono(audio_bytes)
        if Config.ENABLE_LIVE_AUDIO_EMOTION and len(audio_bytes) >= 100
        else None
    )
    emo_res, analysis = _analyze_line_with_emotion(
        state, real_text, speaker, state["industry"], audio_16k=audio_16k
    )
    emotion = emo_res.get("emotion", "Neutral")
    emotion_confidence = emo_res.get("emotion_confidence")
    insight = analysis.get("insight", "")
    jargon_terms = analysis.get("jargon_terms", [])

    state_manager.append(session_id, "emotions", emotion)
    line_data = {
        "speaker": speaker,
        "text": real_text,
        "timestamp": timestamp,
        "duration_sec": 5.0,
        "emotion": emotion,
        "emotion_confidence": emotion_confidence,
        "audio_emotion": emo_res.get("audio_emotion"),
        "text_emotion": emo_res.get("text_emotion"),
        "emotion_source": emo_res.get("emotion_source"),
        "insight": insight,
        "jargon_terms": jargon_terms,
        "real_speech": True
    }
    state_manager.append(session_id, "transcript", line_data)

    socketio.emit("transcript_line", line_data, room=session_id)
    db.save_transcript_line(session_id, line_data)
    socketio.emit("live_transcript", {"speaker": speaker, "text": real_text, "timestamp": timestamp}, room=session_id)

    updated_state = state_manager.get(session_id)
    if not updated_state:
        return line_data

    chart_emotions = get_emotions_chart_data(updated_state["emotions"])
    socketio.emit("live_emotions", chart_emotions, room=session_id)

    speaker_stats = compute_speaker_stats(
        updated_state["transcript"],
        updated_state.get("speaker_roles"),
        updated_state.get("suggested_roles"),
    )
    socketio.emit("speaker_stats_update", {
        "meeting_id": session_id,
        "speaker_stats": speaker_stats,
        "speaker_roles": updated_state.get("speaker_roles", {}),
    }, room=session_id)

    line_count = len(updated_state["transcript"])
    if line_count == 1 or line_count % TOPIC_UPDATE_INTERVAL == 0:
        transcript_so_far = " ".join([f"{l['speaker']}: {l['text']}" for l in updated_state["transcript"]])
        raw_topics = gemini_client.extract_topics(transcript_so_far)
        state_manager.update(session_id, "topics", raw_topics)

        socketio.emit("topics_update", raw_topics, room=session_id)
        formatted_topics = [{"text": t, "value": 70 + (i * 3) % 30} for i, t in enumerate(raw_topics)]
        socketio.emit("live_topics", formatted_topics, room=session_id)

    return line_data


def _session_audio_worker(session_id: str, audio_queue: queue.Queue):
    """Worker thread that processes complete audio blobs sequentially for a single session."""
    while True:
        item = audio_queue.get()
        try:
            if item is None:
                break
            audio_bytes, speaker = item
            process_audio(session_id, audio_bytes, speaker)
        except Exception as e:
            print(f"[Worker][{session_id}] Error processing audio chunk: {e}", file=sys.stderr, flush=True)
        finally:
            audio_queue.task_done()


def _upload_worker_loop():
    """Single-worker loop so uploaded files (Whisper + pyannote diarization) run one at a time on CPU."""
    while True:
        file_path, industry, meeting_id = _upload_queue.get()
        try:
            process_uploaded_file(file_path, industry, meeting_id)
        except Exception as e:
            print(f"[Upload Worker][{meeting_id}] Unhandled error: {e}", file=sys.stderr, flush=True)
        finally:
            _upload_queue.task_done()


def enqueue_uploaded_file(file_path: str, industry: str, meeting_id: str) -> int:
    """Queues an uploaded file for sequential CPU processing and returns the queue position."""
    global _upload_worker_started
    with _upload_lock:
        if not _upload_worker_started:
            t = threading.Thread(target=_upload_worker_loop, daemon=True, name="upload-worker")
            t.start()
            _upload_worker_started = True
    _upload_queue.put((file_path, industry, meeting_id))
    return _upload_queue.qsize()


def enqueue_audio_chunk(session_id: str, audio_bytes: bytes, speaker: str) -> int:
    """Enqueues an audio blob for a session, starting its worker thread if needed, and returns queue size."""
    with _queue_lock:
        audio_queue = _session_queues.get(session_id)
        if audio_queue is None:
            audio_queue = queue.Queue()
            _session_queues[session_id] = audio_queue
            worker = threading.Thread(
                target=_session_audio_worker,
                args=(session_id, audio_queue),
                daemon=True,
                name=f"audio-worker-{session_id}",
            )
            _session_workers[session_id] = worker
            worker.start()

    audio_queue.put((audio_bytes, speaker))
    return audio_queue.qsize()


def stop_session_worker(session_id: str, timeout: float = 15.0):
    """Signals the session audio worker to finish queued items and exit."""
    with _queue_lock:
        audio_queue = _session_queues.pop(session_id, None)
        worker = _session_workers.pop(session_id, None)

    if audio_queue is not None:
        audio_queue.put(None)
    if worker is not None and worker.is_alive():
        worker.join(timeout=timeout)

# Helper: aggregates a list of emotion strings into a percentage dict for the frontend chart
def get_emotions_chart_data(emotions_list):
    if not emotions_list:
        return {"Neutral": 100}
    counts = {}
    for emo in emotions_list:
        counts[emo] = counts.get(emo, 0) + 1
    total = len(emotions_list)
    return {k: round((v / total) * 100) for k, v in counts.items()}

# Helper: compiles structural summary JSON object into standard markdown
def format_summary_markdown(summary_data):
    summary_md = f"### Executive Summary\n{summary_data.get('summary', 'No summary available.')}\n\n### Key Takeaways\n"
    for topic in summary_data.get('key_topics', []):
        summary_md += f"- {topic}\n"
    if not summary_data.get('key_topics'):
        summary_md += "- No key topics recorded.\n"
        
    summary_md += "\n### Decisions\n"
    for dec in summary_data.get('decisions', []):
        summary_md += f"- {dec}\n"
    if not summary_data.get('decisions'):
        summary_md += "- No specific decisions recorded.\n"

    summary_md += "\n### Action Items\n"
    for action in summary_data.get('action_items', []):
        owner = action.get('owner', 'Unassigned')
        task = action.get('task', 'Pending task')
        deadline = action.get('deadline', 'TBD')
        summary_md += f"- **{owner}**: {task} (Deadline: {deadline})\n"
    if not summary_data.get('action_items'):
        summary_md += "- No immediate action items.\n"
        
    return summary_md

def _finalize_and_compile_report(
    meeting_id: str,
    industry: str,
    diarization_error: str | None = None,
) -> dict:
    """Shared final report compiler used by both /api/end and upload completion."""
    updated_state = state_manager.get(meeting_id)
    transcript = updated_state.get("transcript", [])
    emotions = updated_state.get("emotions", [])
    full_text = " ".join([f"{l['speaker']}: {l['text']}" for l in transcript])

    if not updated_state.get("topics"):
        raw_topics = gemini_client.extract_topics(full_text)
        state_manager.update(meeting_id, "topics", raw_topics)

    emotions_count = {}
    for emo in emotions:
        emotions_count[emo] = emotions_count.get(emo, 0) + 1
    emotions_list = [{"emotion": k, "count": v} for k, v in emotions_count.items()]

    summary_res = gemini_client.generate_summary(full_text, emotions_list, industry)
    if not summary_res.get("key_topics") and updated_state.get("topics"):
        summary_res["key_topics"] = list(updated_state["topics"])

    suggested_roles = gemini_client.suggest_speaker_roles(transcript, industry)
    if suggested_roles:
        state_manager.update(meeting_id, "suggested_roles", suggested_roles)

    existing_roles = dict(updated_state.get("speaker_roles") or db.get_speaker_roles(meeting_id) or {})
    merged_roles = dict(suggested_roles)
    merged_roles.update(existing_roles)
    if merged_roles:
        state_manager.update(meeting_id, "speaker_roles", merged_roles)
        db.update_speaker_roles(meeting_id, merged_roles)

    speaker_stats = compute_speaker_stats(transcript, merged_roles, suggested_roles)
    summary_res["speaker_stats"] = speaker_stats

    db.save_summary(meeting_id, summary_res)
    updated_state = state_manager.get(meeting_id)
    chart_emotions = get_emotions_chart_data(updated_state["emotions"])
    formatted_topics = [{"text": t, "value": 70 + (i * 3) % 30} for i, t in enumerate(updated_state["topics"])]

    email_to = updated_state.get("email")
    if email_to:
        email_thread = threading.Thread(
            target=email_sender.send_meeting_report,
            args=(email_to, summary_res, meeting_id)
        )
        email_thread.daemon = True
        email_thread.start()

    report_payload = {
        "status": "success",
        "session_id": meeting_id,
        "meeting_id": meeting_id,
        "industry": industry,
        "transcript": transcript,
        "topics": formatted_topics,
        "emotions": chart_emotions,
        "summary": summary_res.get("summary", ""),
        "key_topics": summary_res.get("key_topics", []),
        "decisions": summary_res.get("decisions", []),
        "action_items": summary_res.get("action_items", []),
        "emotional_insights": summary_res.get("emotional_insights", []),
        "overall_sentiment": summary_res.get("overall_sentiment", "Neutral"),
        "speaker_stats": speaker_stats,
        "speaker_roles": merged_roles,
        "report": summary_res,
    }
    if diarization_error:
        report_payload["diarization_warning"] = diarization_error

    state_manager.update(meeting_id, "final_report", report_payload)
    return report_payload


# Background Worker Thread for batch audio processing
def process_uploaded_file(file_path, industry, meeting_id):
    try:
        print(f"[Thread] Starting batch audio processing on {file_path}...", flush=True)
        socketio.emit("upload_progress", {"meeting_id": meeting_id, "stage": "transcribing", "message": "Transcribing audio on CPU..."}, room=meeting_id)
        whisper_segments = transcribe_file(file_path)

        diarization_intervals = []
        diarization_error = None
        if whisper_segments:
            socketio.emit("upload_progress", {"meeting_id": meeting_id, "stage": "diarizing", "message": "Running speaker diarization on CPU..."}, room=meeting_id)
            diarization_intervals, diarization_error = diarize_with_status(file_path)
            if diarization_error:
                socketio.emit("upload_progress", {"meeting_id": meeting_id, "stage": "diarization_warning", "message": diarization_error}, room=meeting_id)

        aligned_segments = assign_speakers(whisper_segments, diarization_intervals, diarization_error=diarization_error)

        segments = []
        for seg in aligned_segments:
            text = (seg.get("text") or "").strip()
            if not text:
                continue
            start_f = float(seg.get("start", 0.0))
            end_f = float(seg.get("end", start_f))
            start_sec = int(start_f)
            min_part = start_sec // 60
            sec_part = start_sec % 60
            timestamp = f"{min_part}:{sec_part:02d}"
            segments.append({
                "speaker": seg.get("speaker", "Unknown"),
                "text": text,
                "timestamp": timestamp,
                "start": start_f,
                "end": end_f,
                "duration_sec": max(0.0, end_f - start_f),
            })

        # Honest empty report if no speech was detected
        if not segments:
            print(f"[Thread] No speech detected in uploaded file for room {meeting_id}.", flush=True)
            state_manager.end(meeting_id)
            db.end_meeting(meeting_id)
            socketio.emit("final_report", {
                "status": "no_speech",
                "message": "No speech detected",
                "industry": industry,
                "transcript": [],
                "topics": [],
                "emotions": {},
                "summary": "",
                "key_topics": [],
                "decisions": [],
                "action_items": [],
                "emotional_insights": [],
                "overall_sentiment": "Neutral",
                "speaker_stats": [],
            }, room=meeting_id)
            state_manager.delete(meeting_id)
            return

        if whisper_segments:
            socketio.emit("upload_progress", {"meeting_id": meeting_id, "stage": "analyzing", "message": "Analyzing transcript and generating summary..."}, room=meeting_id)

        full_audio_16k = (
            decode_file_to_16k_mono(file_path)
            if segments and Config.ENABLE_LIVE_AUDIO_EMOTION
            else None
        )

        # 2. For each segment: runs HF voice+text emotion + analyze_line + scan_for_jargon
        for idx, seg in enumerate(segments):
            state = state_manager.get(meeting_id)
            if not state or not state["active"]:
                print(f"[Thread] Session {meeting_id} is no longer active. Aborting file processing.", flush=True)
                return

            text = seg["text"]
            speaker = seg["speaker"]
            timestamp = seg["timestamp"]
            duration_sec = seg["duration_sec"]

            seg_audio = None
            if full_audio_16k is not None and full_audio_16k.size > 0:
                s_idx = max(0, int(seg.get("start", 0.0) * 16000))
                e_idx = min(full_audio_16k.size, int(seg.get("end", 0.0) * 16000))
                if e_idx > s_idx:
                    seg_audio = full_audio_16k[s_idx:e_idx]

            emo_res, analysis = _analyze_line_with_emotion(
                state, text, speaker, industry, audio_16k=seg_audio
            )
            emotion = emo_res.get("emotion", "Neutral")
            emotion_confidence = emo_res.get("emotion_confidence")
            insight = analysis.get("insight", "")
            jargon_terms = analysis.get("jargon_terms", [])

            state_manager.append(meeting_id, "emotions", emotion)

            line_data = {
                "speaker": speaker,
                "text": text,
                "timestamp": timestamp,
                "duration_sec": duration_sec,
                "emotion": emotion,
                "emotion_confidence": emotion_confidence,
                "audio_emotion": emo_res.get("audio_emotion"),
                "text_emotion": emo_res.get("text_emotion"),
                "emotion_source": emo_res.get("emotion_source"),
                "insight": insight,
                "jargon_terms": jargon_terms
            }
            state_manager.append(meeting_id, "transcript", line_data)
            db.save_transcript_line(meeting_id, line_data)

            socketio.emit("transcript_line", line_data, room=meeting_id)
            socketio.emit("live_transcript", {"speaker": speaker, "text": text, "timestamp": timestamp}, room=meeting_id)

            updated_state = state_manager.get(meeting_id)
            if updated_state:
                chart_emotions = get_emotions_chart_data(updated_state["emotions"])
                socketio.emit("live_emotions", chart_emotions, room=meeting_id)
                speaker_stats = compute_speaker_stats(updated_state["transcript"], updated_state.get("speaker_roles"))
                socketio.emit("speaker_stats_update", {
                    "meeting_id": meeting_id,
                    "speaker_stats": speaker_stats,
                    "speaker_roles": updated_state.get("speaker_roles", {}),
                }, room=meeting_id)

            # Update topics every 3 segments instead of every 10
            if (idx + 1) == 1 or (idx + 1) % TOPIC_UPDATE_INTERVAL == 0:
                updated_state = state_manager.get(meeting_id)
                if updated_state:
                    transcript_so_far = " ".join([f"{l['speaker']}: {l['text']}" for l in updated_state["transcript"]])
                    raw_topics = gemini_client.extract_topics(transcript_so_far)
                    state_manager.update(meeting_id, "topics", raw_topics)

                    socketio.emit("topics_update", raw_topics, room=meeting_id)
                    formatted_topics = [{"text": t, "value": 70 + (i * 3) % 30} for i, t in enumerate(raw_topics)]
                    socketio.emit("live_topics", formatted_topics, room=meeting_id)

        updated_state = state_manager.get(meeting_id)
        if updated_state:
            if not updated_state["topics"] or len(segments) % TOPIC_UPDATE_INTERVAL != 0:
                transcript_so_far = " ".join([f"{l['speaker']}: {l['text']}" for l in updated_state["transcript"]])
                raw_topics = gemini_client.extract_topics(transcript_so_far)
                state_manager.update(meeting_id, "topics", raw_topics)

                socketio.emit("topics_update", raw_topics, room=meeting_id)
                formatted_topics = [{"text": t, "value": 70 + (i * 3) % 30} for i, t in enumerate(raw_topics)]
                socketio.emit("live_topics", formatted_topics, room=meeting_id)

            report_payload = _finalize_and_compile_report(meeting_id, industry, diarization_error=diarization_error)
            state_manager.end(meeting_id)

            socketio.emit("upload_progress", {"meeting_id": meeting_id, "stage": "complete", "message": "Processing complete."}, room=meeting_id)
            socketio.emit("final_report", report_payload, room=meeting_id)
            state_manager.delete(meeting_id)
            print(f"[Thread] Finished processing. Emitted final compiled report for room {meeting_id}.", flush=True)

    except Exception as e:
        print(f"[Thread] Error in background file processing: {e}", file=sys.stderr, flush=True)
    finally:
        # Delete temp file
        if os.path.exists(file_path):
            try:
                os.remove(file_path)
            except Exception as df:
                print(f"[Thread] Failed to remove temp file: {df}", file=sys.stderr, flush=True)


# HTTP REST Endpoints

@app.route('/', methods=['GET'])
def serve_dashboard():
    """Serve the VibeNote dashboard UI."""
    return send_from_directory(FRONTEND_DIR, 'index.html')


@app.route('/api/health', methods=['GET'])
def health_status():
    """Health check / API status endpoint."""
    return jsonify({
        "status": "online",
        "service": "VibeNote AI Backend Pipeline",
        "engine": "Flask + Flask-SocketIO (threading)",
        "models_loaded": {
            "whisper": f"faster-whisper (live={Config.WHISPER_LIVE_MODEL}, upload={Config.WHISPER_UPLOAD_MODEL}, device=cpu, compute_type=int8)",
            "audio_emotion": f"{emotion_analyzer.AUDIO_EMOTION_REPO} (int8, cpu)",
            "text_emotion": f"{emotion_analyzer.TEXT_EMOTION_REPO} (int8, cpu)",
            "gemini": gemini_client.get_gemini_configured(),
            "groq": gemini_client.get_groq_client() is not None
        }
    })


def _user_owns_meeting(meeting_id: str, user_id: int) -> tuple[bool, bool]:
    """Returns (exists, owned_by_user)."""
    state = state_manager.get(meeting_id)
    if state is not None:
        return True, state.get("user_id") == user_id
    db_meeting = db.get_meeting(meeting_id)
    if db_meeting is not None:
        return True, db_meeting.get("user_id") == user_id
    return False, False


# Auth Endpoints

@app.route('/api/auth/register', methods=['POST'])
def api_auth_register():
    data = request.get_json() or {}
    email = (data.get('email') or '').strip().lower()
    password = data.get('password') or ''
    name = (data.get('name') or '').strip()

    if not email or '@' not in email or '.' not in email.split('@')[-1]:
        return jsonify({"status": "error", "message": "Please enter a valid email address."}), 400
    if len(password) < 6:
        return jsonify({"status": "error", "message": "Password must be at least 6 characters."}), 400
    if db.get_user_by_email(email):
        return jsonify({"status": "error", "message": "An account with this email already exists."}), 409

    pw_hash = generate_password_hash(password)
    user_row = db.create_user(email, pw_hash, name=name)
    user = User(user_row)
    login_user(user)
    return jsonify({"status": "success", "user": user.to_dict()}), 201


@app.route('/api/auth/login', methods=['POST'])
def api_auth_login():
    data = request.get_json() or {}
    email = (data.get('email') or '').strip().lower()
    password = data.get('password') or ''

    user_row = db.get_user_by_email(email) if email else None
    if not user_row or not check_password_hash(user_row["password_hash"], password):
        return jsonify({"status": "error", "message": "Invalid email or password."}), 401

    user = User(user_row)
    login_user(user)
    return jsonify({"status": "success", "user": user.to_dict()})


@app.route('/api/auth/logout', methods=['POST'])
def api_auth_logout():
    token = _extract_bearer_token(request)
    if token and current_user.is_authenticated:
        db.revoke_api_token(token, user_id=current_user.id)
    logout_user()
    return jsonify({"status": "success"})


@app.route('/api/auth/me', methods=['GET'])
def api_auth_me():
    if not current_user.is_authenticated:
        return jsonify({"authenticated": False, "message": "Not authenticated"}), 401
    return jsonify({"authenticated": True, "user": current_user.to_dict()})


@app.route('/api/auth/extension-token', methods=['POST'])
def api_auth_extension_token():
    """Issues a revocable Bearer token for the Chrome extension without storing the password."""
    data = request.get_json() or {}
    email = (data.get('email') or '').strip().lower()
    password = data.get('password') or ''
    label = (data.get('label') or 'chrome-extension').strip()

    user_row = db.get_user_by_email(email) if email else None
    if not user_row or not check_password_hash(user_row["password_hash"], password):
        return jsonify({"status": "error", "message": "Invalid email or password."}), 401

    raw_token = db.create_api_token(user_row["id"], label=label)
    user = User(user_row)
    return jsonify({
        "status": "success",
        "token": raw_token,
        "user": user.to_dict(),
    })


@app.route('/api/auth/revoke-token', methods=['POST'])
@login_required
def api_auth_revoke_token():
    data = request.get_json() or {}
    if data.get("all"):
        db.revoke_all_user_tokens(current_user.id)
        return jsonify({"status": "success", "message": "All extension tokens revoked."})

    token = data.get("token") or _extract_bearer_token(request)
    if not token:
        return jsonify({"status": "error", "message": "Token required."}), 400
    revoked = db.revoke_api_token(token, user_id=current_user.id)
    if not revoked:
        return jsonify({"status": "error", "message": "Token not found."}), 404
    return jsonify({"status": "success"})


@app.route('/api/sessions/active', methods=['GET'])
@login_required
def api_active_sessions():
    """Returns currently active sessions belonging to the authenticated user."""
    sessions = state_manager.get_all_active_details(user_id=current_user.id)
    extension_session = next((s for s in reversed(sessions) if s.get("mode") == "extension"), None)
    return jsonify({
        "sessions": sessions,
        "extension_session": extension_session,
    })


def monitor_and_send_joined_notification(to_email, platform, meeting_id):
    start_time = time.time()
    while time.time() - start_time < 300: # 5 minutes max
        bot = bot_launcher.active_bots.get(meeting_id)
        if bot and bot.status == "live":
            email_sender.send_bot_joined_notification(to_email, platform, meeting_id)
            break
        elif not bot or bot.status in ["stopped", "error"]:
            break
        time.sleep(1)


@app.route('/api/join', methods=['POST'])
@login_required
def api_join():
    """
    POST /api/join
    Receives {url, industry, email, mode}
    Validates mode ('extension', 'mic', or 'bot'), launches bot only for 'bot', and returns session detail.
    """
    data = request.get_json() or {}
    mode = data.get('mode')
    if isinstance(mode, str):
        mode = mode.strip().lower()
    if mode not in VALID_JOIN_MODES:
        return jsonify({
            "status": "error",
            "message": f"Invalid mode '{mode}'. Must be one of: {', '.join(VALID_JOIN_MODES)}."
        }), 400

    url = data.get('url', 'http://localhost')
    industry = data.get('industry', 'Manufacturing').lower()
    email = (data.get('email') or '').strip() or current_user.email

    # 1. Determine platform based on mode/URL
    if mode == "mic":
        platform = "Microphone"
    else:
        url_lower = url.lower()
        if "meet.google" in url_lower or "google.com" in url_lower:
            platform = "Google Meet"
        elif "zoom.us" in url_lower or "zoom" in url_lower:
            platform = "Zoom"
        elif "teams.live" in url_lower or "teams.microsoft" in url_lower or "teams" in url_lower:
            platform = "Microsoft Teams"
        else:
            platform = "Chrome Extension" if mode == "extension" else "Web Browser"

    meeting_id = f"sess_{uuid.uuid4().hex[:8]}"
    state_manager.create(meeting_id, industry, email, mode=mode, user_id=current_user.id)
    state_manager.update(meeting_id, "platform", platform)

    print(f"Session Joined: {meeting_id} | User: {current_user.id} | Mode: {mode} | Platform: {platform} | Industry: {industry}", flush=True)

    # Launch the headless meeting bot ONLY when mode == "bot"
    if mode == "bot":
        try:
            bot_platform = bot_launcher.launch_bot(
                url,
                meeting_id,
                industry,
                socketio,
                audio_processor=process_audio,
            )
        except RuntimeError as bot_err:
            state_manager.delete(meeting_id)
            return jsonify({"status": "error", "message": str(bot_err)}), 409

        if bot_platform:
            platform = bot_platform
            state_manager.update(meeting_id, "platform", platform)

        if email:
            t = threading.Thread(target=monitor_and_send_joined_notification, args=(email, platform, meeting_id))
            t.daemon = True
            t.start()

    db.save_meeting(meeting_id, platform, industry, email, user_id=current_user.id)
    socketio.emit("session_started", {
        "session_id": meeting_id,
        "meeting_id": meeting_id,
        "mode": mode,
        "platform": platform,
        "industry": industry,
    }, room=f"user_{current_user.id}")
    return jsonify({
        "status": "ready",
        "meeting_id": meeting_id,
        "platform": platform,
        "mode": mode,
        "session_id": meeting_id
    })


@app.route('/api/upload', methods=['POST'])
@login_required
def api_upload():
    """
    POST /api/upload
    Receives multipart audio file
    Saves to /tmp/, runs pipeline in single-worker background queue, returns processing status.
    """
    if 'file' not in request.files:
        return jsonify({"status": "error", "message": "No file part in the request"}), 400
        
    file = request.files['file']
    safe_name = secure_filename(file.filename or '')
    if not safe_name:
        return jsonify({"status": "error", "message": "No selected file"}), 400
    ext = safe_name.rsplit('.', 1)[-1].lower() if '.' in safe_name else ''
    if ext not in Config.ALLOWED_AUDIO_EXTENSIONS:
        return jsonify({
            "status": "error",
            "message": f"Unsupported file type '.{ext}'. Allowed audio formats: {', '.join(sorted(Config.ALLOWED_AUDIO_EXTENSIONS))}."
        }), 400

    industry = request.form.get('industry', 'Manufacturing').lower()
    if industry not in ["manufacturing", "construction", "financial services"]:
        industry = "manufacturing"
    email = (request.form.get('email') or '').strip() or current_user.email

    # Save to temp directory
    temp_dir = tempfile.gettempdir()
    file_id = uuid.uuid4().hex[:8]
    filename = f"{file_id}_{safe_name}"
    file_path = os.path.join(temp_dir, filename)
    file.save(file_path)
    
    print(f"File uploaded to {file_path}. Resetting meeting state to background processing...", flush=True)
    
    meeting_id = f"sess_{uuid.uuid4().hex[:8]}"
    state_manager.create(meeting_id, industry, email, mode="upload", user_id=current_user.id)
    state_manager.update(meeting_id, "platform", "Uploaded Audio")
    db.save_meeting(meeting_id, "Uploaded Audio", industry, email, user_id=current_user.id)

    queue_pos = enqueue_uploaded_file(file_path, industry, meeting_id)
    socketio.emit("upload_progress", {
        "meeting_id": meeting_id,
        "stage": "queued",
        "queue_position": queue_pos,
        "message": f"Queued for transcription and diarization (position {queue_pos})...",
    }, room=meeting_id)

    return jsonify({
        "status": "processing",
        "meeting_id": meeting_id,
        "session_id": meeting_id,
        "queue_position": queue_pos
    })


@app.route('/api/end', methods=['POST'])
@login_required
def api_end():
    """
    POST /api/end
    Idempotently drains queued live audio, sets active=False, builds full transcript,
    runs generate_summary if speech exists, and broadcasts final_report/session_ended to the room.
    """
    data = request.get_json() or {}
    session_id = data.get('session_id') or data.get('meeting_id')

    if not session_id:
        return jsonify({"status": "error", "message": "Invalid session ID"}), 400

    state = state_manager.get(session_id)
    if not state:
        db_meeting = db.get_meeting(session_id)
        if not db_meeting:
            return jsonify({"status": "error", "message": "Session not found"}), 404
        if db_meeting.get("user_id") != current_user.id:
            return jsonify({"status": "error", "message": "Forbidden: you do not own this session."}), 403
        db_summary = db.get_summary(session_id)
        db_transcript = db.get_transcript(session_id)
        if not db_transcript and not db_summary:
            return jsonify({
                "status": "no_speech",
                "message": "No speech detected",
                "session_id": session_id,
                "meeting_id": session_id,
                "industry": db_meeting.get("industry", "manufacturing"),
                "transcript": [],
                "topics": [],
                "emotions": {},
                "summary": "",
                "key_topics": [],
                "decisions": [],
                "action_items": [],
                "emotional_insights": [],
                "overall_sentiment": "Neutral",
                "speaker_stats": [],
            })
        emotions = [l.get("emotion", "Neutral") for l in db_transcript]
        raw_topics = (db_summary or {}).get("key_topics", [])
        return jsonify({
            "status": "success",
            "session_id": session_id,
            "meeting_id": session_id,
            "industry": db_meeting.get("industry", "manufacturing"),
            "transcript": db_transcript,
            "topics": [{"text": t, "value": 70 + (i * 3) % 30} for i, t in enumerate(raw_topics)],
            "emotions": get_emotions_chart_data(emotions),
            "summary": (db_summary or {}).get("summary", ""),
            "key_topics": raw_topics,
            "decisions": (db_summary or {}).get("decisions", []),
            "action_items": (db_summary or {}).get("action_items", []),
            "emotional_insights": (db_summary or {}).get("emotional_insights", []),
            "overall_sentiment": (db_summary or {}).get("overall_sentiment", "Neutral"),
            "speaker_stats": (db_summary or {}).get("speaker_stats", []),
            "speaker_roles": db.get_speaker_roles(session_id),
        })
    if state.get("user_id") != current_user.id:
        return jsonify({"status": "error", "message": "Forbidden: you do not own this session."}), 403

    should_finalize, cached_report = state_manager.claim_end(session_id)
    if not should_finalize:
        # Already finalized or currently finalizing — return cached report if available
        if cached_report is not None:
            return jsonify(cached_report)
        return jsonify({
            "status": "ended",
            "session_id": session_id,
            "meeting_id": session_id,
            "message": "Session already ended",
            "transcript": state.get("transcript", []),
            "topics": [],
            "emotions": get_emotions_chart_data(state.get("emotions", [])),
            "summary": "",
        })

    # Drain already-queued chunks before reading transcript
    stop_session_worker(session_id)

    # Stop the headless meeting bot if one was launched
    if state.get("mode") == "bot":
        bot_launcher.stop_bot(session_id)

    state = state_manager.get(session_id)
    industry = state["industry"]

    # Honest empty report if no speech was detected — no LLM call, no fake summary, no email
    if not state["transcript"]:
        db.end_meeting(session_id)
        empty_report = {
            "status": "no_speech",
            "message": "No speech detected",
            "session_id": session_id,
            "meeting_id": session_id,
            "industry": industry,
            "transcript": [],
            "topics": [],
            "emotions": {},
            "summary": "",
            "key_topics": [],
            "decisions": [],
            "action_items": [],
            "emotional_insights": [],
            "overall_sentiment": "Neutral",
            "speaker_stats": [],
        }
        state_manager.update(session_id, "final_report", empty_report)
        socketio.emit("final_report", empty_report, room=session_id)
        socketio.emit("session_ended", {"session_id": session_id, "meeting_id": session_id}, room=session_id)
        state_manager.delete(session_id)
        print(f"Session {session_id} ended with no speech detected.", flush=True)
        return jsonify(empty_report)

    final_report = _finalize_and_compile_report(session_id, industry)
    socketio.emit("final_report", final_report, room=session_id)
    socketio.emit("session_ended", {"session_id": session_id, "meeting_id": session_id}, room=session_id)
    state_manager.delete(session_id)

    print(f"Session {session_id} finalized and ended.", flush=True)
    return jsonify(final_report)


@app.route('/api/state/<meeting_id>', methods=['GET'])
@login_required
def api_state(meeting_id):
    """
    GET /api/state/<meeting_id>
    Returns the meeting state for the requested meeting_id.
    """
    state = state_manager.get(meeting_id)
    if not state:
        return jsonify({"status": "error", "message": "Meeting not found"}), 404
    if state.get("user_id") != current_user.id:
        return jsonify({"status": "error", "message": "Forbidden"}), 403
    return jsonify(state)


@app.route('/api/meetings', methods=['GET'])
@login_required
def api_meetings():
    """
    GET /api/meetings
    Returns list of all active meetings for the current user.
    """
    return jsonify(state_manager.get_all_active_details(user_id=current_user.id))


@app.route('/api/history', methods=['GET'])
@login_required
def api_history():
    return jsonify(db.get_all_meetings(user_id=current_user.id))


@app.route('/api/meeting/<meeting_id>/transcript', methods=['GET'])
@login_required
def api_meeting_transcript(meeting_id):
    exists, owned = _user_owns_meeting(meeting_id, current_user.id)
    if not exists:
        return jsonify({"status": "error", "message": "Meeting not found"}), 404
    if not owned:
        return jsonify({"status": "error", "message": "Forbidden"}), 403
    return jsonify(db.get_transcript(meeting_id))


@app.route('/api/meeting/<meeting_id>/summary', methods=['GET'])
@login_required
def api_meeting_summary(meeting_id):
    exists, owned = _user_owns_meeting(meeting_id, current_user.id)
    if not exists:
        return jsonify({"status": "error", "message": "Meeting not found"}), 404
    if not owned:
        return jsonify({"status": "error", "message": "Forbidden"}), 403
    summary_data = db.get_summary(meeting_id)
    if not summary_data:
        return jsonify(None)
    roles = db.get_speaker_roles(meeting_id)
    transcript = db.get_transcript(meeting_id)
    summary_data["speaker_roles"] = roles
    if transcript:
        summary_data["speaker_stats"] = compute_speaker_stats(transcript, roles)
    return jsonify(summary_data)


@app.route('/api/meeting/<meeting_id>/roles', methods=['POST'])
@login_required
def api_update_speaker_roles(meeting_id):
    exists, owned = _user_owns_meeting(meeting_id, current_user.id)
    if not exists:
        return jsonify({"status": "error", "message": "Meeting not found"}), 404
    if not owned:
        return jsonify({"status": "error", "message": "Forbidden"}), 403

    data = request.get_json() or {}
    incoming = data.get("roles")
    if not isinstance(incoming, dict):
        return jsonify({"status": "error", "message": "Invalid roles payload."}), 400

    clean_roles = {}
    for spk, role in incoming.items():
        role_str = str(role).strip().title()
        if role_str not in VALID_SPEAKER_ROLES:
            return jsonify({"status": "error", "message": f"Invalid role '{role}'. Must be Sales, Client, or Other."}), 400
        clean_roles[str(spk)] = role_str

    db.update_speaker_roles(meeting_id, clean_roles)
    state = state_manager.get(meeting_id)
    if state is not None:
        state_manager.update(meeting_id, "speaker_roles", clean_roles)
        transcript = state.get("transcript", [])
        suggested = state.get("suggested_roles", {})
    else:
        transcript = db.get_transcript(meeting_id)
        suggested = {}

    stats = compute_speaker_stats(transcript, clean_roles, suggested)
    existing_summary = db.get_summary(meeting_id)
    if existing_summary:
        existing_summary["speaker_stats"] = stats
        db.save_summary(meeting_id, existing_summary)

    socketio.emit("speaker_stats_update", {
        "meeting_id": meeting_id,
        "speaker_stats": stats,
        "speaker_roles": clean_roles,
    }, room=meeting_id)

    return jsonify({"status": "success", "speaker_roles": clean_roles, "speaker_stats": stats})


@app.route('/api/meeting/<meeting_id>/roles/suggest', methods=['POST'])
@login_required
def api_suggest_speaker_roles(meeting_id):
    exists, owned = _user_owns_meeting(meeting_id, current_user.id)
    if not exists:
        return jsonify({"status": "error", "message": "Meeting not found"}), 404
    if not owned:
        return jsonify({"status": "error", "message": "Forbidden"}), 403

    state = state_manager.get(meeting_id)
    if state is not None:
        transcript = state.get("transcript", [])
        industry = state.get("industry", "manufacturing")
        existing_roles = dict(state.get("speaker_roles") or {})
    else:
        meeting_row = db.get_meeting(meeting_id) or {}
        transcript = db.get_transcript(meeting_id)
        industry = meeting_row.get("industry", "manufacturing")
        existing_roles = db.get_speaker_roles(meeting_id)

    suggested = gemini_client.suggest_speaker_roles(transcript, industry)
    merged = dict(suggested)
    merged.update(existing_roles)

    db.update_speaker_roles(meeting_id, merged)
    if state is not None:
        state_manager.update(meeting_id, "suggested_roles", suggested)
        state_manager.update(meeting_id, "speaker_roles", merged)

    stats = compute_speaker_stats(transcript, merged, suggested)
    socketio.emit("speaker_stats_update", {
        "meeting_id": meeting_id,
        "speaker_stats": stats,
        "speaker_roles": merged,
    }, room=meeting_id)

    return jsonify({"status": "success", "suggested_roles": suggested, "speaker_roles": merged, "speaker_stats": stats})


# Custom Industry Glossary Endpoints (Authenticated & User-Scoped)

@app.route('/api/glossary', methods=['GET'])
@login_required
def api_get_glossary():
    industry = knowledge_base.normalize_industry(request.args.get("industry") or "manufacturing")
    if industry not in knowledge_base.SUPPORTED_INDUSTRIES:
        return jsonify({"status": "error", "message": f"Unsupported industry '{industry}'."}), 400
    custom_terms = db.list_custom_glossary_terms(current_user.id, industry)
    entries = knowledge_base.get_glossary_entries(industry, custom_terms)
    return jsonify({
        "status": "success",
        "industry": industry,
        "terms": entries,
        "custom_terms": custom_terms,
    })


@app.route('/api/glossary', methods=['POST'])
@login_required
def api_add_glossary_term():
    data = request.get_json(silent=True) or {}
    industry = knowledge_base.normalize_industry(data.get("industry") or "manufacturing")
    term = (data.get("term") or "").strip()
    full_form = (data.get("full_form") or term).strip()
    plain_english = (data.get("plain_english") or "").strip()

    if industry not in knowledge_base.SUPPORTED_INDUSTRIES:
        return jsonify({"status": "error", "message": f"Unsupported industry '{industry}'."}), 400
    if not term or not plain_english:
        return jsonify({"status": "error", "message": "Term and plain English definition are required."}), 400

    try:
        created = db.add_custom_glossary_term(
            user_id=current_user.id,
            industry=industry,
            term=term,
            full_form=full_form,
            plain_english=plain_english,
        )
        return jsonify({"status": "success", "term": created}), 201
    except ValueError as ve:
        return jsonify({"status": "error", "message": str(ve)}), 409


@app.route('/api/glossary/<int:term_id>', methods=['PUT'])
@login_required
def api_update_glossary_term(term_id: int):
    existing = db.get_custom_glossary_term(term_id)
    if not existing:
        return jsonify({"status": "error", "message": "Glossary term not found."}), 404
    if int(existing["user_id"]) != int(current_user.id):
        return jsonify({"status": "error", "message": "Forbidden"}), 403

    data = request.get_json(silent=True) or {}
    industry = data.get("industry")
    if industry is not None:
        industry = knowledge_base.normalize_industry(industry)
        if industry not in knowledge_base.SUPPORTED_INDUSTRIES:
            return jsonify({"status": "error", "message": f"Unsupported industry '{industry}'."}), 400

    term = data.get("term")
    if term is not None and not str(term).strip():
        return jsonify({"status": "error", "message": "Term cannot be empty."}), 400
    plain_english = data.get("plain_english")
    if plain_english is not None and not str(plain_english).strip():
        return jsonify({"status": "error", "message": "Definition cannot be empty."}), 400

    try:
        updated = db.update_custom_glossary_term(
            term_id=term_id,
            user_id=current_user.id,
            industry=industry,
            term=term,
            full_form=data.get("full_form"),
            plain_english=plain_english,
        )
        return jsonify({"status": "success", "term": updated})
    except ValueError as ve:
        return jsonify({"status": "error", "message": str(ve)}), 409


@app.route('/api/glossary/<int:term_id>', methods=['DELETE'])
@login_required
def api_delete_glossary_term(term_id: int):
    existing = db.get_custom_glossary_term(term_id)
    if not existing:
        return jsonify({"status": "error", "message": "Glossary term not found."}), 404
    if int(existing["user_id"]) != int(current_user.id):
        return jsonify({"status": "error", "message": "Forbidden"}), 403

    db.delete_custom_glossary_term(term_id, current_user.id)
    return jsonify({"status": "success"})


@app.route('/api/bot/status/<meeting_id>', methods=['GET'])
@login_required
def api_bot_status(meeting_id):
    """
    GET /api/bot/status/<meeting_id>
    Returns the current state and status logs of the headless meeting bot.
    """
    exists, owned = _user_owns_meeting(meeting_id, current_user.id)
    if not exists:
        return jsonify({"status": "error", "message": "Meeting not found"}), 404
    if not owned:
        return jsonify({"status": "error", "message": "Forbidden"}), 403
    status_info = bot_launcher.get_bot_status_info(meeting_id)
    return jsonify(status_info)


# WebSockets Handlers (Authenticated & User-Isolated)

_socket_users: dict[str, int] = {}
_socket_lock = threading.Lock()


def _resolve_socket_user_id(auth=None) -> int | None:
    if current_user.is_authenticated:
        return int(current_user.id)
    token = None
    if isinstance(auth, dict):
        token = auth.get("token")
    if not token:
        token = _extract_bearer_token(request)
    if token:
        user_row = db.get_user_by_token(token)
        if user_row:
            return int(user_row["id"])
    return None


def _get_socket_user_id() -> int | None:
    with _socket_lock:
        return _socket_users.get(request.sid)


@socketio.on('connect')
def handle_connect(auth=None):
    user_id = _resolve_socket_user_id(auth)
    if user_id is None:
        print("Rejected unauthenticated WebSocket connection.", flush=True)
        return False
    with _socket_lock:
        _socket_users[request.sid] = user_id
    join_room(f"user_{user_id}")
    print(f"WebSocket client connected (user_id={user_id}).", flush=True)


@socketio.on('disconnect')
def handle_disconnect():
    with _socket_lock:
        _socket_users.pop(request.sid, None)
    print("WebSocket client disconnected.", flush=True)


@socketio.on('join_room')
def handle_join_room(data):
    user_id = _get_socket_user_id()
    if user_id is None or not isinstance(data, dict):
        emit('auth_error', {"message": "Authentication required."})
        return
    meeting_id = data.get('meeting_id') or data.get('session_id')
    if not meeting_id:
        return
    exists, owned = _user_owns_meeting(meeting_id, user_id)
    if not exists or not owned:
        emit('auth_error', {"message": "Forbidden: cannot join this meeting room."})
        return
    join_room(meeting_id)
    print(f"Client (user_id={user_id}) joined Socket room: {meeting_id}", flush=True)
    emit('session_joined', {"status": "success", "meeting_id": meeting_id}, room=meeting_id)


@socketio.on('join_session')
def handle_join_session(data):
    user_id = _get_socket_user_id()
    if user_id is None or not isinstance(data, dict):
        emit('auth_error', {"message": "Authentication required."})
        return
    session_id = data.get('session_id') or data.get('meeting_id')
    if not session_id:
        return
    exists, owned = _user_owns_meeting(session_id, user_id)
    if not exists or not owned:
        emit('auth_error', {"message": "Forbidden: cannot join this session room."})
        return
    join_room(session_id)
    print(f"Client (user_id={user_id}) joined Socket room: {session_id}", flush=True)
    emit('session_joined', {"status": "success", "session_id": session_id}, room=session_id)


@socketio.on('audio_chunk')
def handle_audio_chunk(data):
    """
    WebSocket event "audio_chunk"
    Receives {audio/chunk: base64 complete WebM/WAV clip, speaker: str, session_id/meeting_id: str}.
    Requires authenticated socket owning the session.
    """
    user_id = _get_socket_user_id()
    if user_id is None:
        emit('auth_error', {"message": "Authentication required."})
        return
    if not isinstance(data, dict):
        return

    session_id = data.get('session_id') or data.get('meeting_id')
    audio_base64 = data.get('audio') or data.get('chunk')
    speaker = data.get('speaker') or "Speaker"

    if not session_id or not audio_base64:
        return

    state = state_manager.get(session_id)
    if not state or not state["active"]:
        return
    if state.get("user_id") != user_id:
        emit('auth_error', {"message": "Forbidden: cannot stream audio to another user's session."})
        return

    try:
        audio_bytes = base64.b64decode(audio_base64)
    except Exception as de:
        print(f"Failed to decode base64 chunk: {de}", file=sys.stderr, flush=True)
        return

    if not audio_bytes:
        return

    qsize = enqueue_audio_chunk(session_id, audio_bytes, speaker)
    if qsize > Config.QUEUE_BEHIND_THRESHOLD:
        print(f"[Queue Warning][{session_id}] Processing is behind (queue size: {qsize}).", flush=True)
        emit(
            "processing_warning",
            {
                "status": "behind",
                "message": f"Processing is behind ({qsize} audio clips queued).",
                "queue_size": qsize,
            },
            room=session_id,
        )


if __name__ == '__main__':
    port = Config.PORT
    debug = Config.DEBUG
    load_models_at_startup()
    emotion_analyzer.load_emotion_models_at_startup()
    print(f"Starting VibeNote Backend Server on port {port}...", flush=True)
    socketio.run(app, host='0.0.0.0', port=port, debug=debug, allow_unsafe_werkzeug=True)
