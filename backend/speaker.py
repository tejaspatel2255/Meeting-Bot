import os
import sys

from config import Config
import torch
import torchaudio
from pyannote.audio import Pipeline

# Module-level cache for the Pyannote Diarization pipeline
_pipeline = None
_pipeline_initialized = False
_pipeline_error = None


def get_diarization_pipeline():
    """
    Lazily loads the Pyannote speaker diarization pipeline once.
    Requires HF_TOKEN env variable to download models from Hugging Face.
    Forces the pipeline to run on CPU.
    """
    global _pipeline, _pipeline_initialized, _pipeline_error
    if not _pipeline_initialized:
        _pipeline_initialized = True
        hf_token = Config.HF_TOKEN

        if not hf_token:
            _pipeline_error = "Speaker diarization unavailable: HF_TOKEN is not configured."
            print(f"Warning: {_pipeline_error}", file=sys.stderr, flush=True)
            return None

        print("Loading Pyannote Speaker Diarization pipeline (3.1) on CPU...", flush=True)
        try:
            _pipeline = Pipeline.from_pretrained(
                "pyannote/speaker-diarization-3.1",
                token=hf_token
            )
            if _pipeline is not None:
                _pipeline.to(torch.device("cpu"))
                _pipeline_error = None
                print("Pyannote Speaker Diarization pipeline loaded successfully on CPU.", flush=True)
            else:
                _pipeline_error = "Pyannote pipeline returned None during initialization."
                print(_pipeline_error, file=sys.stderr, flush=True)
        except Exception as e:
            _pipeline_error = (
                f"Failed to load Pyannote diarization pipeline: {e}. "
                "Verify HF_TOKEN and license acceptance for pyannote/speaker-diarization-3.1 and pyannote/segmentation-3.0."
            )
            print(_pipeline_error, file=sys.stderr, flush=True)
            _pipeline = None

    return _pipeline


def _load_waveform_cpu(file_path: str) -> tuple[torch.Tensor, int]:
    """Loads any audio container safely into a CPU tensor (channels, samples) and sample rate."""
    try:
        from transcriber import _decode_with_pyav
        audio_array = _decode_with_pyav(file_path)
        if len(audio_array) > 0:
            waveform = torch.from_numpy(audio_array.copy()).unsqueeze(0)
            return waveform, 16000
    except Exception:
        pass

    waveform, sample_rate = torchaudio.load(file_path)
    if waveform.device.type != "cpu":
        waveform = waveform.to("cpu")
    return waveform, int(sample_rate)


def _extract_annotation(diarize_output):
    """Handles pyannote.audio 4.x DiarizeOutput (speaker_diarization) and legacy Annotation."""
    if hasattr(diarize_output, "speaker_diarization"):
        return diarize_output.speaker_diarization
    return diarize_output


def diarize_with_status(file_path: str) -> tuple[list[dict], str | None]:
    """
    Executes speaker diarization on CPU for an uploaded audio file.
    Returns (intervals, error_message). error_message is None when diarization succeeded.
    """
    if not file_path or not os.path.exists(file_path):
        msg = f"Speaker diarization failed: file not found ({file_path})."
        print(msg, file=sys.stderr, flush=True)
        return [], msg

    pipeline = get_diarization_pipeline()
    if pipeline is None:
        return [], (_pipeline_error or "Speaker diarization pipeline is unavailable.")

    try:
        print(f"Running Pyannote speaker diarization on CPU for: {file_path}...", flush=True)
        waveform, sample_rate = _load_waveform_cpu(file_path)
        diarize_output = pipeline({"waveform": waveform, "sample_rate": sample_rate})
        annotation = _extract_annotation(diarize_output)

        intervals = []
        for turn, _, speaker in annotation.itertracks(yield_label=True):
            intervals.append({
                "speaker": str(speaker),
                "start": float(turn.start),
                "end": float(turn.end)
            })

        print(f"Diarization complete. Found {len(intervals)} speaker intervals.", flush=True)
        return intervals, None

    except Exception as e:
        msg = f"Speaker diarization failed: {e}"
        print(msg, file=sys.stderr, flush=True)
        return [], msg


def diarize(file_path: str) -> list[dict]:
    """Compatibility wrapper returning diarization intervals list."""
    intervals, _ = diarize_with_status(file_path)
    return intervals
