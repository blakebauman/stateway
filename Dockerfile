# syntax=docker/dockerfile:1
# Central stateway service: MCP gateway proxy, decision API and, when configured, hosted runs
# and the workbench.
# Build: docker build -t stateway-service .
# Run:   docker run -p 8080:8080 -v ./config:/etc/stateway:ro -v stateway-data:/var/lib/stateway \
#          -e STATEWAY_SERVICE_TOKEN_HASHES=... stateway-service

FROM ghcr.io/astral-sh/uv:0.13.13@sha256:b22461f453ec935bce4a4c3f81f6a0b108868936a28d19ba268187a561bb27af AS uv

# The workbench: static files only. Nothing from this stage but its output reaches the image.
FROM node:26-slim@sha256:0266f6c9d930c7e62881a56f737231ea23fc02b0e96703da0784a09032f71389 AS web
WORKDIR /src/web
COPY web/package.json web/pnpm-lock.yaml web/pnpm-workspace.yaml ./
COPY web/ui/package.json ui/
COPY web/workbench/package.json workbench/
RUN corepack enable && pnpm install --frozen-lockfile
COPY web .
# The page's tests read the runtime package's golden events.
COPY packages/runtime/tests/fixtures /src/packages/runtime/tests/fixtures
RUN pnpm check && pnpm test && pnpm build

FROM python:3.14-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604 AS build
COPY --from=uv /uv /bin/uv
WORKDIR /src
COPY . .
COPY --from=web /src/web/workbench/build/client packages/service/src/stateway_service/workbench_assets
RUN for package in stateway-telemetry stateway-policy stateway-skills stateway-gateway \
        stateway-harness stateway-evals stateway-runtime stateway-knowledge \
        stateway-service; do \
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
