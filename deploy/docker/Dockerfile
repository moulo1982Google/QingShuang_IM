ARG PYTHON_IMAGE=python:3.12-slim
FROM ${PYTHON_IMAGE}

ARG APT_MIRROR=
ARG PIP_INDEX_URL=
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN if [ -n "$APT_MIRROR" ]; then sed -i "s|http://deb.debian.org|${APT_MIRROR}|g" /etc/apt/sources.list.d/debian.sources; fi \
    && apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/* \
    && if [ -n "$PIP_INDEX_URL" ]; then pip install --no-cache-dir -i "$PIP_INDEX_URL" edge-tts==7.4.2; else pip install --no-cache-dir edge-tts==7.4.2; fi \
    && groupadd -g 10001 qsim && useradd -u 10001 -g 10001 -M -s /usr/sbin/nologin qsim

WORKDIR /app
COPY --chown=10001:10001 server/ /app/server/
COPY --chown=10001:10001 web/ /app/web/

USER 10001:10001
EXPOSE 18765

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
  CMD ["python3", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:18765/health', timeout=3).read()"]

CMD ["python3", "-u", "/app/server/relay_server.py"]
