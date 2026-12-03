# syntax=docker/dockerfile:1

# --- Stage 1: Build the React + Vite frontend --------------------------------
FROM node:22-slim AS frontend-builder

WORKDIR /app/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# --- Stage 2: Runtime image (FastAPI + mvdirector + weaveshift + FFmpeg + built UI)
FROM python:3.12-slim

ARG MVDIRECTOR_SPEC="git+https://github.com/songfilm-ai/mvdirector.git@latest"
ARG WEAVESHIFT_SPEC="git+https://github.com/songfilm-ai/weaveshift.git"
# CPU PyTorch for SyncNet lip-sync QC. Build with --build-arg SYNCNET=0 for a smaller image;
# Live projects then fall back to MediaPipe lip-sync QC.
ARG SYNCNET=1

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    SONGFILM_DATA_DIR=/data \
    SONGFILM_STATIC_DIR=/app/static

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg libsndfile1 libgl1 libglib2.0-0 git \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY LICENSE ./
COPY backend/pyproject.toml backend/README.md ./backend/
COPY backend/src ./backend/src
RUN pip install --upgrade pip \
    && if [ "${SYNCNET}" = "1" ]; then \
        pip install "torch>=2.1,<3" --index-url https://download.pytorch.org/whl/cpu; \
    fi \
    && pip install "${MVDIRECTOR_SPEC}" "${WEAVESHIFT_SPEC}" ./backend

COPY --from=frontend-builder /app/frontend/dist /app/static

RUN useradd --create-home --shell /bin/sh songfilm \
    && mkdir -p /data \
    && chown -R songfilm:songfilm /app /data

USER songfilm
VOLUME ["/data"]
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=3)" || exit 1

CMD ["uvicorn", "songfilm_api.main:app", "--host", "0.0.0.0", "--port", "8000"]
