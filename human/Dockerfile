# Build context: repository root. Only explicit source paths are copied.
FROM node:22-bookworm-slim AS ui
WORKDIR /src/human/ui
COPY human/ui/package.json human/ui/package-lock.json ./
RUN npm ci
COPY human/ui/index.html human/ui/main.ts human/ui/style.css human/ui/tsconfig.json human/ui/vite.config.mjs ./
COPY human/ui/src ./src
RUN npm run build

FROM ghcr.io/astral-sh/uv:0.12.0 AS uv
FROM python:3.12-slim-bookworm
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /app/human
COPY battle/pyproject.toml battle/uv.lock battle/README.md /app/battle/
COPY battle/src /app/battle/src
COPY human/pyproject.toml human/uv.lock ./
COPY human/src ./src
RUN uv sync --locked --no-dev --no-editable
COPY --from=ui /src/human/dist /app/ui
ENV PATH="/app/human/.venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
USER 21002:22002
ENTRYPOINT ["python", "-m", "vizdoom_human"]
