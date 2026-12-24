FROM node:26.15.1-bookworm-slim@sha256:91800df00693b328158b9ed5ed77eb28d63afdba500fed37789eed57dc17e214 AS web
WORKDIR /app/web
COPY web/package.json web/package-lock.json ./
RUN --mount=type=secret,id=ca \
    if [ -f /run/secrets/ca ]; then export NODE_EXTRA_CA_CERTS=/run/secrets/ca; fi \
    && npm install --global npm@12.2.3 --no-audit --no-fund && npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build

FROM python:3.14.11-slim-bookworm@sha256:4d84f2ac464feeb211ba2fdc3e8766446938404b01ab71b16171404119d20b85 AS build
COPY --from=ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f /uv /usr/local/bin/uv
WORKDIR /app
ENV UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY scripts/build_hook.py scripts/
COPY src/ src/
COPY --from=web /app/src/pdftrans/server/static/ src/pdftrans/server/static/
RUN --mount=type=cache,target=/root/.cache/uv --mount=type=secret,id=ca \
    if [ -f /run/secrets/ca ]; then export SSL_CERT_FILE=/run/secrets/ca; fi \
    && uv sync --locked --no-dev --no-editable

FROM python:3.14.11-slim-bookworm@sha256:4d84f2ac464feeb211ba2fdc3e8766446938404b01ab71b16171404119d20b85
RUN --mount=type=secret,id=ca,mode=0444 \
    if [ -f /run/secrets/ca ]; then set -- -o Acquire::https::CaInfo=/run/secrets/ca; fi \
    && sed -i "s#http://deb.debian.org#https://deb.debian.org#g" /etc/apt/sources.list.d/debian.sources \
    && apt-get "$@" -o APT::Update::Error-Mode=any update \
    && apt-get "$@" install -y --no-install-recommends libgomp1 libglib2.0-0 tesseract-ocr-eng tini \
    && rm -rf /var/lib/apt/lists/* \
    && useradd -m -u 10001 -d /data pdftrans
ENV PATH="/app/.venv/bin:$PATH" HOME=/data PYTHONDONTWRITEBYTECODE=1 TESSDATA_PREFIX=/usr/share/tesseract-ocr/5/tessdata
WORKDIR /data
COPY --from=build /app/.venv /app/.venv
USER 10001:10001
EXPOSE 7860
# Reap orphaned PDF helpers if the supervisor must replace a worker.
ENTRYPOINT ["/usr/bin/tini", "--", "pdftrans"]
CMD ["serve"]
