# pdf2myst converter image: Python CLI + mystmd (for validation and rendering).
# GROBID runs as a separate service — see docker-compose.yml.
FROM node:22-bookworm-slim

ARG MYSTMD_VERSION=1.13.0

RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 python3-venv ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 && npm install -g "mystmd@${MYSTMD_VERSION}" \
 && npm cache clean --force

WORKDIR /opt/pdf2myst
COPY pyproject.toml README.md ./
COPY src ./src
RUN python3 -m venv /opt/venv \
 && /opt/venv/bin/pip install --no-cache-dir . \
 && useradd --create-home --uid 1000 pdf2myst || true

ENV PATH="/opt/venv/bin:${PATH}" \
    GROBID_URL="http://grobid:8070" \
    PYTHONUNBUFFERED=1

USER 1000
WORKDIR /work
ENTRYPOINT ["pdf2myst"]
CMD ["--help"]
