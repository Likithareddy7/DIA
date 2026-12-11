# DIA backend image for Cloud Run (see gcp/README.md). Cloud Run sets PORT; the API listens on it.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PORT=8080

WORKDIR /app

# Editable install keeps the package in /app/src, so config/ and data/ are found next to it (/app).
COPY pyproject.toml requirements.txt ./
COPY src ./src
RUN pip install -e ".[gcp]"
COPY config ./config

# Run as a normal user. data/ holds the SQLite database and the mail queue.
RUN useradd --create-home --uid 10001 dia && mkdir -p /app/data && chown -R dia /app/data
USER dia

EXPOSE 8080
CMD ["sh", "-c", "exec python -m dia serve --host 0.0.0.0 --port ${PORT}"]
