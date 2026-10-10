FROM node:22-bookworm-slim AS frontend
WORKDIR /build
COPY frontend/package*.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 && rm -rf /var/lib/apt/lists/*
COPY requirements-lock.txt ./
RUN pip install --no-cache-dir -r requirements-lock.txt
COPY src/ src/
COPY scripts/ scripts/
COPY config/ config/
COPY models/ models/
COPY --from=frontend /build/dist frontend/dist/
RUN useradd --uid 10001 --create-home spark && mkdir -p /app/data && chown spark:spark /app/data
USER spark
ENTRYPOINT ["python", "scripts/serve_remote.py"]
