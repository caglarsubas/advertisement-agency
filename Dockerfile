FROM node:22-bookworm-slim AS web
WORKDIR /build
COPY frontend/package*.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim-bookworm
COPY --from=ghcr.io/astral-sh/uv:0.7.17 /uv /usr/local/bin/uv
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg espeak-ng fonts-dejavu-core && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --extra infrastructure
COPY studio/ studio/
COPY --from=web /build/dist/ frontend/dist/
RUN useradd -m studio && mkdir -p /data && chown studio:studio /data
USER studio
ENV STUDIO_DATA_DIR=/data PATH=/app/.venv/bin:$PATH
EXPOSE 8000
CMD ["uvicorn","studio.api:app","--host","0.0.0.0","--port","8000"]
