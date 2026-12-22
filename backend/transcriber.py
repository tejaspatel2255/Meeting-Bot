import io
import os
import sys
import tempfile
import threading
import av
import numpy as np
import soundfile as sf
import scipy.signal

from config import Config
import torch
from faster_whisper import WhisperModel
from vad import contains_speech

# Limit PyTorch CPU threads so the web server stays responsive
torch.set_num_threads(max(1, Config.WHISPER_CPU_THREADS))

# Module-level caches for faster-whisper models (loaded once, reused across requests)
_models: dict[str, WhisperModel] = {}
_model_lock = threading.Lock()


def _load_whisper_model(model_name: str) -> WhisperModel:
    """Loads and caches a faster-whisper model explicitly on CPU with int8 quantization."""
    with _model_lock:
        if model_name not in _models:
            print(
                f"Loading faster-whisper '{model_name}' on CPU (compute_type=int8, cpu_threads={Config.WHISPER_CPU_THREADS})...",
                flush=True,
            )
            try:
                _models[model_name] = WhisperModel(
                    model_name,
                    device="cpu",
                    compute_type="int8",
                    cpu_threads=Config.WHISPER_CPU_THREADS,
                )
                print(f"faster-whisper '{model_name}' loaded successfully.", flush=True)
            except Exception as e:
                print(f"Failed to load faster-whisper '{model_name}': {e}", file=sys.stderr, flush=True)
                raise
        return _models[model_name]


def get_live_model() -> WhisperModel:
    """Returns the cached live transcription model on CPU."""
    return _load_whisper_model(Config.WHISPER_LIVE_MODEL)


def get_upload_model() -> WhisperModel:
    """Returns the cached upload transcription model on CPU."""
    return _load_whisper_model(Config.WHISPER_UPLOAD_MODEL)


def load_models_at_startup() -> dict[str, str]:
    """Preloads live and upload speech models at server startup."""
    get_live_model()
    get_upload_model()
    return {
        "live_model": Config.WHISPER_LIVE_MODEL,
        "upload_model": Config.WHISPER_UPLOAD_MODEL,
        "device": "cpu",
        "compute_type": "int8",
        "cpu_threads": Config.WHISPER_CPU_THREADS,
    }


def _decode_with_pyav(source) -> np.ndarray:
    """Decodes a file path or file-like object to 16kHz mono float32 numpy array using PyAV."""
    resampler = av.audio.resampler.AudioResampler(
        format="s16",
        layout="mono",
        rate=16000,
    )
    raw_buffer = io.BytesIO()
    with av.open(source, mode="r") as container:
        for frame in container.decode(audio=0):
            for resampled in resampler.resample(frame):
                raw_buffer.write(resampled.to_ndarray())
        # Flush any buffered samples from resampler
        for resampled in resampler.resample(None):
            raw_buffer.write(resampled.to_ndarray())

    if raw_buffer.getbuffer().nbytes == 0:
        return np.array([], dtype=np.float32)

    return np.frombuffer(raw_buffer.getbuffer(), dtype=np.int16).astype(np.float32) / 32768.0


def _decode_chunk_to_16k_mono(audio_bytes: bytes) -> np.ndarray:
    """Decodes raw audio bytes (e.g. WebM/Opus or WAV) to 16kHz float32 mono numpy array."""
    # Fast path: in-memory decode via PyAV
    try:
        return _decode_with_pyav(io.BytesIO(audio_bytes))
    except Exception:
        pass

    # Fallback: write to a temporary file for container formats requiring seekable input
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=".webm") as temp_file:
            temp_file.write(audio_bytes)
            temp_path = temp_file.name

        try:
            data, samplerate = sf.read(temp_path)
            if len(data.shape) > 1:
                data = data.mean(axis=1)
            if samplerate != 16000:
                num_samples = int(len(data) * 16000 / samplerate)
                data = scipy.signal.resample(data, num_samples)
            return data.astype(np.float32)
        except Exception as sf_err:
            try:
                return _decode_with_pyav(temp_path)
            except Exception as av_err:
                raise RuntimeError(f"Audio loading failed. Soundfile: {sf_err}. PyAV: {av_err}")
    finally:
        if temp_path and os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except Exception as cleanup_err:
                print(f"Error removing temp file {temp_path}: {cleanup_err}", file=sys.stderr, flush=True)


def decode_chunk_to_16k_mono(audio_bytes: bytes) -> np.ndarray:
    """Safely decodes audio bytes to a 16kHz float32 mono numpy array (empty on failure)."""
    if not audio_bytes:
        return np.array([], dtype=np.float32)
    try:
        return _decode_chunk_to_16k_mono(audio_bytes)
    except Exception:
        return np.array([], dtype=np.float32)


def decode_file_to_16k_mono(file_path: str) -> np.ndarray:
    """Safely decodes a local audio file to a 16kHz float32 mono numpy array."""
    if not file_path or not os.path.exists(file_path):
        return np.array([], dtype=np.float32)
    try:
        return _decode_with_pyav(file_path)
    except Exception:
        return np.array([], dtype=np.float32)


def transcribe_chunk(audio_bytes: bytes) -> str | None:
    """
    Accepts raw audio bytes (complete WebM/Opus or WAV clip), converts to
    16kHz float32 numpy array, runs VAD gate, and transcribes using faster-whisper on CPU.
    Returns None if silence or very short output.
    """
    if not audio_bytes or len(audio_bytes) == 0:
        return None

    try:
        audio_array = _decode_chunk_to_16k_mono(audio_bytes)

        # VAD gate — check before sending to Whisper
        if not contains_speech(audio_array):
            return None   # skip — no speech detected

        # Run inference using the cached live model
        model = get_live_model()
        segments, _ = model.transcribe(audio_array, language="en")
        text = " ".join(seg.text.strip() for seg in segments if seg.text).strip()

        # Additional guard: skip very short outputs (likely noise artifacts)
        if len(text) < 3:
            return None

        return text

    except Exception as e:
        print(f"Error in transcribe_chunk: {e}", file=sys.stderr, flush=True)
        return None


def transcribe_file(file_path: str) -> list[dict]:
    """
    Transcribes a full audio file from local path using the upload faster-whisper model on CPU.
    Returns segments in the format: [{"start": float, "end": float, "text": str, "speaker": "Unknown"}]
    """
    if not file_path or not os.path.exists(file_path):
        print(f"File not found: {file_path}", file=sys.stderr, flush=True)
        return []

    try:
        model = get_upload_model()
        print(f"Running faster-whisper '{Config.WHISPER_UPLOAD_MODEL}' on CPU for file: {file_path}...", flush=True)

        audio_array = _decode_with_pyav(file_path)
        if len(audio_array) == 0:
            return []

        segments_iter, _ = model.transcribe(audio_array, vad_filter=True)
        transcribed_segments = []

        for seg in segments_iter:
            text = (seg.text or "").strip()
            if not text:
                continue
            transcribed_segments.append({
                "start": float(seg.start),
                "end": float(seg.end),
                "text": text,
                "speaker": "Unknown"
            })

        return transcribed_segments

    except Exception as e:
        print(f"Error in transcribe_file: {e}", file=sys.stderr, flush=True)
        return []


def assign_speakers(
    segments: list[dict],
    diarization: list[dict],
    diarization_error: str | None = None,
) -> list[dict]:
    """
    Maps Whisper transcribed segments to pyannote diarized speakers based on timestamp overlap.
    When diarization failed (diarization_error is set), keeps speaker as 'Unknown' instead of
    silently labelling everyone 'Speaker 1'.
    """
    if not segments:
        return []

    if not diarization:
        fallback_label = "Unknown" if diarization_error else "Speaker 1"
        for seg in segments:
            seg["speaker"] = fallback_label
        return segments

    for seg in segments:
        seg_start = seg["start"]
        seg_end = seg["end"]
        
        speaker_overlaps = {}
        
        # Calculate overlap duration for each speaker
        for diar in diarization:
            diar_start = diar["start"]
            diar_end = diar["end"]
            speaker = diar["speaker"]
            
            # Find intersection of [seg_start, seg_end] and [diar_start, diar_end]
            overlap_start = max(seg_start, diar_start)
            overlap_end = min(seg_end, diar_end)
            overlap_duration = max(0.0, overlap_end - overlap_start)
            
            if overlap_duration > 0:
                speaker_overlaps[speaker] = speaker_overlaps.get(speaker, 0.0) + overlap_duration

        if speaker_overlaps:
            # Assign the speaker with the maximum overlap duration
            best_speaker = max(speaker_overlaps, key=speaker_overlaps.get)
            seg["speaker"] = best_speaker
        else:
            # Fallback: Find the closest speaker interval in time
            closest_speaker = "Unknown"
            min_dist = float('inf')
            
            for diar in diarization:
                if diar["end"] < seg_start:
                    dist = seg_start - diar["end"]
                else:
                    dist = diar["start"] - seg_end
                
                if dist < min_dist:
                    min_dist = dist
                    closest_speaker = diar["speaker"]
            
            seg["speaker"] = closest_speaker if closest_speaker != "Unknown" else "Speaker 1"

    return segments
