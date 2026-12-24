FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 BILIVISION_OAUTH_STATE_DIR=/app/secrets/oauth
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg libgomp1 ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 bv \
    && install -d -o bv -g bv -m 700 /app/secrets /app/artifacts
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY bili_vision/ bili_vision/
COPY scripts/launch_config.py scripts/
USER bv
HEALTHCHECK --interval=30s --timeout=5s --start-period=120s CMD python -c "import http.client as h; c=h.HTTPConnection('127.0.0.1',8765,timeout=3); c.request('GET','/healthz'); assert c.getresponse().status==200"
CMD ["sh", "-c", "python -m bili_vision.model_setup && exec python scripts/launch_config.py"]
