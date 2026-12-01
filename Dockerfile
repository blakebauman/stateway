# syntax=docker/dockerfile:1
# Central doris service: MCP gateway proxy and decision API.
# Build: docker build -t doris-service .
# Run:   docker run -p 8080:8080 -v ./config:/etc/doris:ro -v doris-data:/var/lib/doris \
#          -e DORIS_SERVICE_TOKEN_HASHES=... doris-service

FROM ghcr.io/astral-sh/uv:0.12.10@sha256:2bb3ebca0a796a155094a27773d290c4b074572e6107f171d88d086682fd2500 AS uv

FROM python:3.14-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604 AS build
COPY --from=uv /uv /bin/uv
WORKDIR /src
COPY . .
RUN for package in doris-telemetry doris-policy doris-gateway doris-service; do \
        uv build --wheel --package "$package" --out-dir /dist || exit 1; \
    done \
    && uv export --locked --no-dev --no-emit-workspace --no-editable --package doris-service \
        --format requirements.txt --output-file /dist/requirements.txt

FROM python:3.14-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604
RUN useradd --system --uid 10001 --home-dir /var/lib/doris --shell /usr/sbin/nologin doris \
    && mkdir -p /var/lib/doris /etc/doris && chown doris /var/lib/doris
COPY --from=build /dist /tmp/dist
RUN python -m pip install --no-cache-dir --require-hashes --only-binary :all: \
        -r /tmp/dist/requirements.txt \
    && python -m pip install --no-cache-dir --no-deps /tmp/dist/*.whl \
    && rm -rf /tmp/dist
USER doris
WORKDIR /var/lib/doris
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=3s \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=2)"]
ENTRYPOINT ["doris"]
CMD ["serve", "--config", "/etc/doris/service.toml", "--host", "0.0.0.0", "--port", "8080"]
