# --build-context model=/path/to/model can override this checkout-local source.
FROM scratch AS model
COPY model/config.json model/checkpoint.pth /

FROM ghcr.io/astral-sh/uv:0.12.0 AS uv
FROM python:3.12-slim-bookworm AS runtime
COPY --from=uv /uv /usr/local/bin/uv
RUN apt-get update && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 libgomp1 libsdl2-2.0-0 libopenal1 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
COPY src ./src
RUN uv sync --locked --no-dev --no-editable --no-cache \
    && stock=$(/app/.venv/bin/python -B -c 'import vizdoom; print(vizdoom.exe_path)') \
    && digest=$(sha256sum "$stock") \
    && printf '%s\n' "${digest%% *}" > "${stock%/*}/vizdoom-stock.sha256" \
    && rm "$stock"
ENV PATH="/app/.venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 HOME=/tmp
USER 21001:22001
ENTRYPOINT ["python", "-m", "vizdoom_training.sf_agent"]

# Operator-prepared model files are read-only image assets.
FROM runtime AS checkpoint-agent
COPY --from=model /config.json /checkpoint.pth /model/
