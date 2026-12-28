FROM node:22-alpine AS frontend-build
WORKDIR /web
COPY frontend/package.json ./
RUN npm install
COPY frontend/index.html frontend/tsconfig.json frontend/vite.config.ts ./
COPY frontend/src ./src
RUN npm run build

FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TRIALFORGE_DB_PATH=/data/trialforge.db \
    LLM_MODE=cached

RUN useradd --create-home --shell /bin/sh appuser \
    && mkdir -p /app /data/cache \
    && chown -R appuser:appuser /app /data

WORKDIR /app
COPY backend/requirements.txt ./backend/requirements.txt
RUN pip install --no-cache-dir -r backend/requirements.txt

COPY --chown=appuser:appuser backend/app ./backend/app
COPY --chown=appuser:appuser config ./config
COPY --from=frontend-build --chown=appuser:appuser /web/dist ./frontend/dist

USER appuser
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health', timeout=3)"]
CMD ["uvicorn", "--app-dir", "backend", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
