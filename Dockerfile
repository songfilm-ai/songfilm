# syntax=docker/dockerfile:1

# --- Stage 1: Build the React + Vite frontend --------------------------------
FROM node:22-slim AS frontend-builder

WORKDIR /app/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# --- Stage 2: Resolve the mvdirector release tag to install ---
FROM python:3.12-slim AS mvdirector-resolver

ARG MVDIRECTOR_REPO="https://github.com/songfilm-ai/mvdirector.git"
# Leave MVDIRECTOR_SPEC empty to install the newest stable mvdirector release tag matching >=2.0
# and <3.0. MVDIRECTOR_TRACK=latest instead installs the commit mvdirector's CI-gated `latest`
# tag points at (only songfilm-enterprise tracks `latest` by default). Pass --build-arg MVDIRECTOR_SPEC="git+https://...@<ref>"
# to pin an explicit ref or fork.
ARG MVDIRECTOR_SPEC=""
ARG MVDIRECTOR_TRACK="release"

ADD "${MVDIRECTOR_REPO}/info/refs?service=git-upload-pack" /tmp/mvdirector-refs
COPY scripts/resolve_mvdirector_tag.py /tmp/resolve_mvdirector_tag.py
RUN python3 /tmp/resolve_mvdirector_tag.py \
      --from-info-refs /tmp/mvdirector-refs \
      --repo="${MVDIRECTOR_REPO}" \
      --override="${MVDIRECTOR_SPEC}" \
      --track="${MVDIRECTOR_TRACK}" \
      --format pip-spec \
    > /mvdirector.spec

# --- Stage 3: Runtime image (FastAPI + mvdirector + weaveshift + FFmpeg + built UI)
FROM python:3.12-slim

# Pinned weaveshift release tag; bump deliberately when SongFilm needs a newer weaveshift.
ARG WEAVESHIFT_SPEC="git+https://github.com/songfilm-ai/weaveshift.git@v1.1.0"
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
RUN pip install --upgrade pip \
    && if [ "${SYNCNET}" = "1" ]; then \
        pip install "torch>=2.1,<3" --index-url https://download.pytorch.org/whl/cpu; \
    fi

# Cache busts automatically whenever a newer mvdirector release tag is published (or, with
# MVDIRECTOR_TRACK=latest, whenever its `latest` tag moves: the resolver pins its commit SHA).
COPY --from=mvdirector-resolver /mvdirector.spec /tmp/mvdirector.spec
COPY backend/pyproject.toml backend/README.md ./backend/
COPY backend/src ./backend/src
RUN MVDIRECTOR_RESOLVED="$(cat /tmp/mvdirector.spec)" \
    && test -n "${MVDIRECTOR_RESOLVED}" \
    && echo "Installing mvdirector: ${MVDIRECTOR_RESOLVED}" \
    && pip install "${MVDIRECTOR_RESOLVED}" "${WEAVESHIFT_SPEC}" ./backend \
    && rm -f /tmp/mvdirector.spec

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
