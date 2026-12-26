FROM python:3.11-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DEBIAN_FRONTEND=noninteractive \
    HF_HOME=/app/.cache/huggingface \
    TORCH_HOME=/app/.cache/torch \
    XDG_CACHE_HOME=/app/.cache \
    PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1

WORKDIR /app

# System dependencies for audio decoding, headless Chromium, and Xvfb
RUN apt-get update && apt-get install -y --no-install-recommends \
    libsndfile1 \
    ffmpeg \
    xvfb \
    pulseaudio \
    chromium \
    && rm -rf /var/lib/apt/lists/*

# Install CPU-only PyTorch & torchaudio first from the PyTorch CPU index
COPY backend/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir torch==2.16.0 torchaudio==2.11.1 --index-url https://download.pytorch.org/whl/cpu && \
    pip install --no-cache-dir -r /app/requirements.txt && \
    if pip list | grep -qiE "(nvidia|cuda|onnxruntime-gpu)"; then \
        echo "ERROR: GPU/CUDA/NVIDIA package detected in CPU-only image!" >&2; \
        exit 1; \
    fi

# Copy application source
COPY backend /app
COPY frontend /frontend

RUN mkdir -p /app/data /app/uploads /app/.cache/huggingface /app/.cache/torch

EXPOSE 5000

CMD ["python", "run.py"]
