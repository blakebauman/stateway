# syntax=docker/dockerfile:1
# Central stateway service: MCP gateway proxy, decision API and, when configured, hosted runs.
# Build: docker build -t stateway-service .
# Run:   docker run -p 8080:8080 -v ./config:/etc/stateway:ro -v stateway-data:/var/lib/stateway \
#          -e STATEWAY_SERVICE_TOKEN_HASHES=... stateway-service

FROM ghcr.io/astral-sh/uv:0.13.10@sha256:a3ea1357342c1a4bf9a0c53a3deb1b55379aefa037338d8113d5771efa01774f AS uv

FROM python:3.14-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604 AS build
COPY --from=uv /uv /bin/uv
WORKDIR /src
COPY . .
RUN for package in stateway-telemetry stateway-policy stateway-skills stateway-gateway \
        stateway-harness stateway-runtime stateway-service; do \
        uv build --wheel --package "$package" --out-dir /dist || exit 1; \
    done \
    && uv export --locked --no-dev --no-emit-workspace --no-editable --package stateway-service \
        --format requirements.txt --output-file /dist/requirements.txt

FROM python:3.14-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604
RUN useradd --system --uid 10001 --home-dir /var/lib/stateway --shell /usr/sbin/nologin stateway \
    && mkdir -p /var/lib/stateway /etc/stateway && chown stateway /var/lib/stateway
COPY --from=build /dist /tmp/dist
RUN python -m pip install --no-cache-dir --require-hashes --only-binary :all: \
        -r /tmp/dist/requirements.txt \
    && python -m pip install --no-cache-dir --no-deps /tmp/dist/*.whl \
    && rm -rf /tmp/dist
USER stateway
WORKDIR /var/lib/stateway
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=3s \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=2)"]
ENTRYPOINT ["stateway"]
CMD ["serve", "--config", "/etc/stateway/service.toml", "--host", "0.0.0.0", "--port", "8080"]
