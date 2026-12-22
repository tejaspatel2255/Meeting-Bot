import abc
import time
import os
import sys
import threading
import numpy as np
import io
import wave
from transcriber import transcribe_chunk
from gemini_client import analyze_line
from database import db

# Shared WebRTC + media element audio capture script injected via add_init_script BEFORE navigation.
# Buffers 5 seconds (80,000 samples @ 16kHz) so each clip is a complete 5-second WAV chunk.
AUDIO_CAPTURE_INIT_SCRIPT = """
(() => {
    if (window.__vibeNoteCaptureInstalled) return;
    window.__vibeNoteCaptureInstalled = true;

    const SAMPLE_RATE = 16000;
    const TARGET_SAMPLES = 80000; // 5 seconds at 16kHz
    let targetCtx = null;
    let mixer = null;
    let processor = null;
    let sampleCounter = 0;
    let floatBuffer = new Float32Array(TARGET_SAMPLES);

    function ensureAudioPipeline() {
        if (targetCtx) {
            if (targetCtx.state === 'suspended') {
                targetCtx.resume().catch(() => {});
            }
            return;
        }
        const AudioCtx = window.AudioContext || window.webkitAudioContext;
        if (!AudioCtx) return;

        targetCtx = new AudioCtx({ sampleRate: SAMPLE_RATE });
        mixer = targetCtx.createChannelMerger(1);
        processor = targetCtx.createScriptProcessor(4096, 1, 1);

        processor.onaudioprocess = (e) => {
            const inputData = e.inputBuffer.getChannelData(0);
            for (let i = 0; i < inputData.length; i++) {
                floatBuffer[sampleCounter++] = inputData[i];
                if (sampleCounter >= TARGET_SAMPLES) {
                    if (typeof window.sendAudioChunk === 'function') {
                        window.sendAudioChunk(Array.from(floatBuffer));
                    }
                    sampleCounter = 0;
                    floatBuffer = new Float32Array(TARGET_SAMPLES);
                }
            }
        };

        mixer.connect(processor);
        processor.connect(targetCtx.destination);
    }

    window.connectStreamToMixer = (stream) => {
        try {
            if (!stream || !stream.getAudioTracks || stream.getAudioTracks().length === 0) return;
            if (stream.__vibeNoteConnected) return;
            stream.__vibeNoteConnected = true;
            ensureAudioPipeline();
            if (!targetCtx || !mixer) return;
            const source = targetCtx.createMediaStreamSource(stream);
            source.connect(mixer);
        } catch (err) {
            console.warn('[VibeNote Bot] Failed to connect audio stream:', err);
        }
    };

    if (typeof window.RTCPeerConnection === 'function') {
        const OrigPC = window.RTCPeerConnection;
        const WrappedPC = function(...args) {
            const pc = new OrigPC(...args);
            pc.addEventListener('track', (e) => {
                if (e.streams && e.streams[0]) {
                    window.connectStreamToMixer(e.streams[0]);
                } else if (e.track && e.track.kind === 'audio' && typeof MediaStream === 'function') {
                    window.connectStreamToMixer(new MediaStream([e.track]));
                }
            });
            return pc;
        };
        WrappedPC.prototype = OrigPC.prototype;
        Object.setPrototypeOf(WrappedPC, OrigPC);
        window.RTCPeerConnection = WrappedPC;

        const origAddTrack = OrigPC.prototype.addTrack;
        OrigPC.prototype.addTrack = function(track, ...streams) {
            if (track && track.kind === 'audio') {
                streams.forEach(stream => window.connectStreamToMixer(stream));
            }
            return origAddTrack.apply(this, [track, ...streams]);
        };
    }

    setInterval(() => {
        if (targetCtx && targetCtx.state === 'suspended') {
            targetCtx.resume().catch(() => {});
        }
        const mediaEls = document.querySelectorAll('audio, video');
        mediaEls.forEach(el => {
            if (el.srcObject && !el.dataset.capturedByVibeNote) {
                el.dataset.capturedByVibeNote = 'true';
                window.connectStreamToMixer(el.srcObject);
            }
        });
    }, 2000);
})();
"""


def float32_pcm_to_wav_bytes(float32_array, samplerate=16000):
    """Converts a numpy Float32 PCM array into 16-bit PCM WAV bytes."""
    clipped = np.clip(float32_array, -1.0, 1.0)
    int16_array = (clipped * 32767.0).astype(np.int16)
    wav_io = io.BytesIO()
    with wave.open(wav_io, 'wb') as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(samplerate)
        wav_file.writeframes(int16_array.tobytes())
    return wav_io.getvalue()


class BaseBot(abc.ABC):
    def __init__(self, url: str, meeting_id: str, industry: str, socketio_instance, audio_processor=None):
        self.url = url
        self.meeting_id = meeting_id
        self.industry = industry
        self.socketio = socketio_instance
        self.audio_processor = audio_processor
        self.running = False
        self._stop_requested = threading.Event()
        self.status = "joining"  # joining | lobby | live | blocked | stopped | error
        self.logs = ["Launching"]
        self.start_time = time.time()
        self.error_msg = None

        # Lobby configuration
        self.lobby_timeout = int(os.getenv("LOBBY_TIMEOUT", 120))
        self.max_lobby_notifications = int(os.getenv("MAX_LOBBY_NOTIFICATIONS", 3))
        self.lobby_entered_at = None
        self.lobby_notifications_sent = 0
        self.last_notification_sent_at = 0

    def log(self, message: str):
        print(f"[Bot][{self.meeting_id}] {message}", flush=True)
        self.logs.append(message)

    @abc.abstractmethod
    def join(self):
        pass

    @abc.abstractmethod
    def capture_audio(self):
        pass

    @abc.abstractmethod
    def leave(self):
        pass

    def start(self):
        """Entrypoint executed on the bot's own dedicated thread."""
        self.running = True
        self._stop_requested.clear()
        try:
            self.log("Navigating")
            self.join()
            if self.running and not self._stop_requested.is_set():
                self.capture_audio()
        except Exception as e:
            self.log(f"Error encountered: {e}")
            if self.status != "blocked":
                self.status = "error"
            self.error_msg = str(e)
            if self.socketio:
                self.socketio.emit("bot_error", {"meeting_id": self.meeting_id, "error": str(e)}, room=self.meeting_id)
        finally:
            self.running = False
            self._stop_requested.set()
            if self.status not in ("error", "blocked"):
                self.status = "stopped"
            self.log("Stopped")
            try:
                self.leave()
            except Exception as e:
                print(f"Error cleanup during leave: {e}", file=sys.stderr, flush=True)

    def stop(self):
        """Thread-safe stop signal. Only sets flags; the bot thread performs Playwright leave/close."""
        self.running = False
        self._stop_requested.set()
        self.log("Stop requested")

    def _send_audio_chunk(self, audio_bytes: bytes):
        if not self.running or self._stop_requested.is_set():
            return

        if self.audio_processor is not None:
            self.audio_processor(self.meeting_id, audio_bytes, "VibeNote Bot")
            return

        # Standalone fallback when instantiated without app's shared process_audio
        text = transcribe_chunk(audio_bytes)
        if not text:
            return

        elapsed_sec = int(time.time() - self.start_time)
        min_part = elapsed_sec // 60
        sec_part = elapsed_sec % 60
        timestamp = f"{min_part}:{sec_part:02d}"

        analysis = analyze_line(text, "VibeNote Bot", self.industry)
        line_data = {
            "speaker": "VibeNote Bot",
            "text": text,
            "timestamp": timestamp,
            "emotion": analysis.get("emotion", "Neutral"),
            "insight": analysis.get("insight", ""),
            "jargon_terms": analysis.get("jargon_terms", []),
            "real_speech": True
        }
        db.save_transcript_line(self.meeting_id, line_data)
        if self.socketio:
            self.socketio.emit("transcript_line", line_data, room=self.meeting_id)
            self.socketio.emit("live_transcript", {"speaker": "VibeNote Bot", "text": text, "timestamp": timestamp}, room=self.meeting_id)

    def _notify(self, type: str, message: str, extra: dict = {}):
        self.log(f"Notification [{type}]: {message}")
        if self.socketio:
            data = {
                "type": type,
                "message": message,
                "meeting_id": self.meeting_id,
                "timestamp": time.time()
            }
            data.update(extra)
            self.socketio.emit("bot_notification", data, room=self.meeting_id)

    def _check_lobby_timeout(self):
        if not self.lobby_entered_at:
            self.lobby_entered_at = time.time()
            self.lobby_notifications_sent = 0
            self.last_notification_sent_at = 0
            
        elapsed = time.time() - self.lobby_entered_at
        if elapsed > self.lobby_timeout:
            now = time.time()
            if self.lobby_notifications_sent == 0 or (now - self.last_notification_sent_at >= 60):
                self.lobby_notifications_sent += 1
                self.last_notification_sent_at = now
                
                if self.lobby_notifications_sent <= self.max_lobby_notifications:
                    self._notify(
                        "lobby_timeout",
                        f"Bot has been waiting in lobby for {int(elapsed // 60)} minutes. Please admit VibeNote Bot from the meeting.",
                        {"waited_seconds": int(elapsed)}
                    )
                else:
                    self._notify(
                        "bot_abandoned",
                        "Bot gave up waiting after 4 minutes. Please rejoin manually or upload a recording."
                    )
                    self.stop()
            
            # Aggregate global emotions spectrum update
            # We can update global state via Socket.IO if needed, but emitting directly is the primary requirement.
