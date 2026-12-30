FROM node:22-alpine AS frontend-build
WORKDIR /web
COPY frontend/package.json ./
RUN npm install
COPY frontend/index.html frontend/tsconfig.json frontend/vite.config.ts ./
COPY frontend/src ./src
RUN npm run build

# Throwaway build stage: extract only the 30 allow-listed, SHA-256-verified PS-03 files.
# The raw archive stays in this stage and is NOT copied into the final runtime image.
FROM python:3.12-slim AS data-prep
WORKDIR /prep
COPY backend/app/__init__.py ./backend/app/__init__.py
COPY backend/app/core/__init__.py ./backend/app/core/__init__.py
COPY backend/app/core/security.py ./backend/app/core/security.py
COPY scripts/prepare_data.py ./scripts/prepare_data.py
COPY materials/ps03/NEST3-PS-03_AI-Powered_Study_Build_from_Digital_Protocol_to_CRF_and_SDTM_files.zip ./materials/ps03/
RUN python scripts/prepare_data.py --out /prep/data/ps03 \
    && find /prep/data/ps03 -type d -exec chmod 0755 {} + \
    && find /prep/data/ps03 -type f -exec chmod 0644 {} +

FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8000 \
    TRIALFORGE_DB_PATH=/data/trialforge.db \
    LLM_MODE=off

RUN useradd --create-home --shell /bin/sh appuser \
    && mkdir -p /app /data/cache \
    && chown -R appuser:appuser /data

WORKDIR /app
COPY backend/requirements.txt ./backend/requirements.txt
RUN pip install --no-cache-dir -r backend/requirements.txt

COPY backend/app ./backend/app
COPY config ./config
COPY --from=data-prep /prep/data/ps03 ./data/ps03
COPY --from=frontend-build /web/dist ./frontend/dist

USER appuser
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import os, urllib.request; port = os.environ.get('PORT', '').strip() or '8000'; urllib.request.urlopen(f'http://127.0.0.1:{port}/api/v1/health', timeout=3)"]
CMD ["python", "-c", "import os; p = os.environ.get('PORT', '').strip() or '8000'; os.execvp('uvicorn', ['uvicorn', '--app-dir', 'backend', 'app.main:app', '--host', '0.0.0.0', '--port', p])"]
