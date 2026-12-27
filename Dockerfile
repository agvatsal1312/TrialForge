FROM node:22-alpine AS frontend-build
WORKDIR /web
COPY frontend/package.json ./
RUN npm install
COPY frontend/ ./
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
WORKDIR /app/backend
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
