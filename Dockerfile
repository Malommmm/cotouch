FROM python:3.12-alpine

RUN apk add --no-cache git \
    && addgroup -S cotouch \
    && adduser -S -G cotouch -h /home/cotouch cotouch \
    && mkdir -p /app /workspace \
    && chown -R cotouch:cotouch /app /workspace

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONIOENCODING=utf-8

WORKDIR /app
COPY --chown=cotouch:cotouch engine ./engine
COPY --chown=cotouch:cotouch scripts ./scripts
COPY --chown=cotouch:cotouch schemas ./schemas
COPY --chown=cotouch:cotouch references ./references
COPY --chown=cotouch:cotouch skills ./skills
COPY --chown=cotouch:cotouch plugin.json mcp.json LICENSE README.md ./

USER cotouch
WORKDIR /workspace

ENTRYPOINT ["python", "/app/scripts/cotouch_cli.py", "mcp"]
