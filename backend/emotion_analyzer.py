import json
import os
import sys
import threading
import numpy as np
import onnxruntime as ort
from huggingface_hub import hf_hub_download
from tokenizers import Tokenizer

from config import Config

# Hugging Face ONNX models (INT8 CPU quantized)
AUDIO_EMOTION_REPO = "onnx-community/Speech-Emotion-Classification-ONNX"
AUDIO_EMOTION_FILE = "onnx/model_int8.onnx"
AUDIO_EMOTION_LICENSE = "apache-2.0"

TEXT_EMOTION_REPO = "SamLowe/roberta-base-go_emotions-onnx"
TEXT_EMOTION_FILE = "onnx/model_quantized.onnx"
TEXT_EMOTION_TOKENIZER = "tokenizer.json"
TEXT_EMOTION_LICENSE = "mit"

# Labels that the audio SER model cannot distinguish (no acoustic class for them)
AUDIO_UNSUPPORTED_LABELS = frozenset({"Confused", "Hesitant", "Enthusiastic"})

# Map audio SER labels (ANG, CAL, DIS, FEA, HAP, NEU, SAD, SUR) -> canonical VibeNote labels
AUDIO_LABEL_MAP = {
    "HAP": "Positive",
    "HAPPY": "Positive",
    "ANG": "Negative",
    "ANGRY": "Negative",
    "DIS": "Negative",
    "DISGUST": "Negative",
    "FEA": "Negative",
    "FEAR": "Negative",
    "FEARFUL": "Negative",
    "SAD": "Negative",
    "NEU": "Neutral",
    "NEUTRAL": "Neutral",
    "CAL": "Neutral",
    "CALM": "Neutral",
    "SUR": "Neutral",
    "SURPRISE": "Neutral",
    "SURPRISED": "Neutral",
}

# Map GoEmotions 28 text labels -> canonical VibeNote labels
TEXT_LABEL_MAP = {
    "confusion": "Confused",
    "nervousness": "Hesitant",
    "embarrassment": "Hesitant",
    "excitement": "Enthusiastic",
    "admiration": "Positive",
    "amusement": "Positive",
    "approval": "Positive",
    "caring": "Positive",
    "gratitude": "Positive",
    "joy": "Positive",
    "love": "Positive",
    "optimism": "Positive",
    "pride": "Positive",
    "relief": "Positive",
    "anger": "Negative",
    "annoyance": "Negative",
    "disappointment": "Negative",
    "disapproval": "Negative",
    "disgust": "Negative",
    "fear": "Negative",
    "grief": "Negative",
    "remorse": "Negative",
    "sadness": "Negative",
    "neutral": "Neutral",
    "curiosity": "Neutral",
    "desire": "Neutral",
    "realization": "Neutral",
    "surprise": "Neutral",
}

_MAX_AUDIO_SAMPLES = 16000 * 15  # cap single clip to 15s for bounded CPU memory/time
_MIN_AUDIO_SAMPLES = 4000        # require >= 0.25s audio

_model_lock = threading.Lock()
_audio_session: ort.InferenceSession | None = None
_audio_id2label: dict[str, str] = {}
_audio_input_name: str = "input_values"

_text_session: ort.InferenceSession | None = None
_text_tokenizer: Tokenizer | None = None
_text_id2label: dict[str, str] = {}


def _cpu_session_options() -> ort.SessionOptions:
    so = ort.SessionOptions()
    so.intra_op_num_threads = max(1, Config.WHISPER_CPU_THREADS)
    so.inter_op_num_threads = 1
    return so


def _download_or_cached(repo_id: str, filename: str) -> str:
    try:
        return hf_hub_download(repo_id=repo_id, filename=filename, local_files_only=True)
    except Exception:
        return hf_hub_download(repo_id=repo_id, filename=filename)


def get_audio_emotion_model():
    """Loads and caches the INT8 ONNX Speech Emotion Recognition model on CPU."""
    global _audio_session, _audio_id2label, _audio_input_name
    if _audio_session is not None:
        return _audio_session, _audio_id2label, _audio_input_name
    with _model_lock:
        if _audio_session is not None:
            return _audio_session, _audio_id2label, _audio_input_name
        try:
            model_path = _download_or_cached(AUDIO_EMOTION_REPO, AUDIO_EMOTION_FILE)
            cfg_path = _download_or_cached(AUDIO_EMOTION_REPO, "config.json")
            with open(cfg_path, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            _audio_id2label = cfg.get("id2label", {})
            _audio_session = ort.InferenceSession(
                model_path,
                sess_options=_cpu_session_options(),
                providers=["CPUExecutionProvider"],
            )
            _audio_input_name = _audio_session.get_inputs()[0].name
            print(f"Loaded Speech Emotion ONNX model ({AUDIO_EMOTION_REPO}) on CPU.", flush=True)
        except Exception as e:
            print(f"Speech Emotion ONNX model unavailable: {e}", file=sys.stderr, flush=True)
            _audio_session = None
    return _audio_session, _audio_id2label, _audio_input_name


def get_text_emotion_model():
    """Loads and caches the quantized INT8 GoEmotions ONNX text model on CPU."""
    global _text_session, _text_tokenizer, _text_id2label
    if _text_session is not None and _text_tokenizer is not None:
        return _text_session, _text_tokenizer, _text_id2label
    with _model_lock:
        if _text_session is not None and _text_tokenizer is not None:
            return _text_session, _text_tokenizer, _text_id2label
        try:
            model_path = _download_or_cached(TEXT_EMOTION_REPO, TEXT_EMOTION_FILE)
            tok_path = _download_or_cached(TEXT_EMOTION_REPO, TEXT_EMOTION_TOKENIZER)
            cfg_path = _download_or_cached(TEXT_EMOTION_REPO, "config.json")
            with open(cfg_path, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            _text_id2label = cfg.get("id2label", {})
            _text_tokenizer = Tokenizer.from_file(tok_path)
            _text_session = ort.InferenceSession(
                model_path,
                sess_options=_cpu_session_options(),
                providers=["CPUExecutionProvider"],
            )
            print(f"Loaded Text Emotion ONNX model ({TEXT_EMOTION_REPO}) on CPU.", flush=True)
        except Exception as e:
            print(f"Text Emotion ONNX model unavailable: {e}", file=sys.stderr, flush=True)
            _text_session = None
            _text_tokenizer = None
    return _text_session, _text_tokenizer, _text_id2label


def load_emotion_models_at_startup() -> dict:
    """Preloads both CPU ONNX emotion models at startup and returns status metadata."""
    aud_sess, _, _ = get_audio_emotion_model()
    txt_sess, _, _ = get_text_emotion_model()
    return {
        "audio_model": AUDIO_EMOTION_REPO if aud_sess is not None else None,
        "text_model": TEXT_EMOTION_REPO if txt_sess is not None else None,
        "device": "cpu",
        "quantization": "int8",
    }


def map_audio_label(raw_label: str) -> str | None:
    """Maps raw Speech Emotion ONNX label to canonical emotion (returns None if unknown)."""
    if not raw_label:
        return None
    return AUDIO_LABEL_MAP.get(str(raw_label).strip().upper())


def map_text_label(raw_label: str) -> str | None:
    """Maps raw GoEmotions label to canonical emotion (returns None if unknown)."""
    if not raw_label:
        return None
    return TEXT_LABEL_MAP.get(str(raw_label).strip().lower())


def analyze_audio_emotion(audio_16k: np.ndarray | None) -> dict | None:
    """
    Runs CPU ONNX Speech Emotion Recognition on 16kHz mono float32 waveform.
    Returns {"emotion": str, "confidence": float, "raw_label": str, "source": "hf_audio"} or None.
    """
    if audio_16k is None or not isinstance(audio_16k, np.ndarray):
        return None
    if audio_16k.size < _MIN_AUDIO_SAMPLES:
        return None
    if not Config.ENABLE_LIVE_AUDIO_EMOTION:
        return None

    sess, id2label, input_name = get_audio_emotion_model()
    if sess is None:
        return None

    arr = audio_16k[:_MAX_AUDIO_SAMPLES].astype(np.float32)
    std = float(arr.std())
    if std < 1e-6:
        return None
    norm = (arr - float(arr.mean())) / (std + 1e-7)

    logits = sess.run(None, {input_name: norm[np.newaxis, :]})[0][0]
    exp_logits = np.exp(logits - np.max(logits))
    probs = exp_logits / np.sum(exp_logits)
    top_idx = int(np.argmax(probs))
    raw_label = str(id2label.get(str(top_idx), id2label.get(top_idx, ""))).strip()
    mapped = map_audio_label(raw_label)
    if not mapped:
        return None

    return {
        "emotion": mapped,
        "confidence": round(float(probs[top_idx]), 4),
        "raw_label": raw_label,
        "source": "hf_audio",
    }


def analyze_text_emotion(text: str) -> dict | None:
    """
    Runs CPU ONNX GoEmotions text emotion classifier.
    Returns {"emotion": str, "confidence": float, "raw_label": str, "source": "hf_text"} or None.
    """
    clean_text = (text or "").strip()
    if not clean_text:
        return None

    sess, tok, id2label = get_text_emotion_model()
    if sess is None or tok is None:
        return None

    enc = tok.encode(clean_text)
    if not enc.ids:
        return None
    input_ids = np.array([enc.ids[:512]], dtype=np.int64)
    attention_mask = np.array([enc.attention_mask[:512]], dtype=np.int64)

    logits = sess.run(None, {"input_ids": input_ids, "attention_mask": attention_mask})[0][0]
    probs = 1.0 / (1.0 + np.exp(-logits))

    # Pick strongest real GoEmotions label, preferring explicit non-neutral signals if clearly strong
    best_idx = int(np.argmax(probs))
    raw_label = str(id2label.get(str(best_idx), id2label.get(best_idx, ""))).strip()
    best_score = float(probs[best_idx])

    # If neutral barely edges out a clear Confusion/Hesitant/Enthusiastic signal (>= 0.25), surface it
    if raw_label.lower() == "neutral":
        ranked = sorted(
            [
                (i, str(id2label.get(str(i), id2label.get(i, ""))).strip(), float(p))
                for i, p in enumerate(probs)
            ],
            key=lambda x: -x[2],
        )
        for _, cand_raw, cand_prob in ranked:
            cand_mapped = map_text_label(cand_raw)
            if cand_mapped and cand_mapped != "Neutral" and cand_prob >= 0.25:
                raw_label = cand_raw
                best_score = cand_prob
                break

    mapped = map_text_label(raw_label)
    if not mapped:
        return None

    return {
        "emotion": mapped,
        "confidence": round(best_score, 4),
        "raw_label": raw_label,
        "source": "hf_text",
    }


def combine_emotions(
    audio_result: dict | None,
    text_result: dict | None,
    llm_emotion: str | None = None,
    llm_confidence: float | None = None,
) -> dict:
    """
    Combines speech tone and text emotion into canonical labels without inventing confidences.
    Explicitly defers to text for labels the speech model cannot detect (Confused, Hesitant, Enthusiastic).
    """
    audio_emo = audio_result.get("emotion") if audio_result else None
    audio_conf = audio_result.get("confidence") if audio_result else None
    text_emo = text_result.get("emotion") if text_result else None
    text_conf = text_result.get("confidence") if text_result else None

    if text_emo in AUDIO_UNSUPPORTED_LABELS:
        return {
            "emotion": text_emo,
            "emotion_confidence": text_conf,
            "audio_emotion": audio_emo,
            "audio_raw_label": audio_result.get("raw_label") if audio_result else None,
            "text_emotion": text_emo,
            "text_raw_label": text_result.get("raw_label") if text_result else None,
            "emotion_source": "text_only_audio_unsupported",
            "note": f"Audio model does not output '{text_emo}'; used HF text model.",
        }

    if audio_result and text_result:
        if audio_emo == text_emo:
            conf = round((float(audio_conf) + float(text_conf)) / 2.0, 4) if (audio_conf is not None and text_conf is not None) else (text_conf or audio_conf)
            return {
                "emotion": text_emo,
                "emotion_confidence": conf,
                "audio_emotion": audio_emo,
                "audio_raw_label": audio_result.get("raw_label"),
                "text_emotion": text_emo,
                "text_raw_label": text_result.get("raw_label"),
                "emotion_source": "audio+text",
            }
        # One side is Neutral while the other detected a clear Positive/Negative signal
        if audio_emo == "Neutral" and text_emo in ("Positive", "Negative"):
            return {
                "emotion": text_emo,
                "emotion_confidence": text_conf,
                "audio_emotion": audio_emo,
                "audio_raw_label": audio_result.get("raw_label"),
                "text_emotion": text_emo,
                "text_raw_label": text_result.get("raw_label"),
                "emotion_source": "audio+text_text_signal",
            }
        if text_emo == "Neutral" and audio_emo in ("Positive", "Negative"):
            return {
                "emotion": audio_emo,
                "emotion_confidence": audio_conf,
                "audio_emotion": audio_emo,
                "audio_raw_label": audio_result.get("raw_label"),
                "text_emotion": text_emo,
                "text_raw_label": text_result.get("raw_label"),
                "emotion_source": "audio+text_audio_signal",
            }
        # Opposite polarity (Positive vs Negative): choose stronger real model probability
        a_val = float(audio_conf or 0.0)
        t_val = float(text_conf or 0.0)
        chosen_emo, chosen_conf = (text_emo, text_conf) if t_val >= a_val else (audio_emo, audio_conf)
        return {
            "emotion": chosen_emo,
            "emotion_confidence": chosen_conf,
            "audio_emotion": audio_emo,
            "audio_raw_label": audio_result.get("raw_label"),
            "text_emotion": text_emo,
            "text_raw_label": text_result.get("raw_label"),
            "emotion_source": "audio+text_higher_confidence",
        }

    if audio_result:
        return {
            "emotion": audio_emo,
            "emotion_confidence": audio_conf,
            "audio_emotion": audio_emo,
            "audio_raw_label": audio_result.get("raw_label"),
            "text_emotion": None,
            "text_raw_label": None,
            "emotion_source": "audio_only",
        }

    if text_result:
        return {
            "emotion": text_emo,
            "emotion_confidence": text_conf,
            "audio_emotion": None,
            "audio_raw_label": None,
            "text_emotion": text_emo,
            "text_raw_label": text_result.get("raw_label"),
            "emotion_source": "text_only",
        }

    if llm_emotion:
        return {
            "emotion": llm_emotion,
            "emotion_confidence": llm_confidence,
            "audio_emotion": None,
            "audio_raw_label": None,
            "text_emotion": None,
            "text_raw_label": None,
            "emotion_source": "llm_only",
        }

    return {
        "emotion": "Neutral",
        "emotion_confidence": None,
        "audio_emotion": None,
        "audio_raw_label": None,
        "text_emotion": None,
        "text_raw_label": None,
        "emotion_source": "unavailable",
    }
