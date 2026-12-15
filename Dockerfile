# syntax=docker/dockerfile:1.7
FROM python:3.12-slim AS builder

WORKDIR /build
RUN pip install --no-cache-dir uv==0.13.15

COPY pyproject.toml uv.lock README.md LICENSE ./
COPY packages ./packages

RUN uv build --package agentos-client --out-dir /wheels \
    && uv build --package agentos-server --out-dir /wheels \
    && uv export --locked --all-packages --no-dev --no-emit-workspace --no-hashes --no-header --output-file /wheels/constraints.txt

FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    AGENTOS_DATA_DIR=/var/lib/agentos

RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin agentos \
    && mkdir -p /var/lib/agentos \
    && chown -R agentos:agentos /var/lib/agentos \
    && chmod 0700 /var/lib/agentos

COPY --from=builder /wheels /wheels
RUN pip install --no-cache-dir --constraint /wheels/constraints.txt /wheels/*.whl \
    && rm -rf /wheels

USER agentos
WORKDIR /home/agentos
EXPOSE 8765

HEALTHCHECK --interval=15s --timeout=3s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/health/live', timeout=2)"

ENTRYPOINT ["agentos"]
CMD ["serve", "--profile", "local", "--data-dir", "/var/lib/agentos", "--port", "8765"]
