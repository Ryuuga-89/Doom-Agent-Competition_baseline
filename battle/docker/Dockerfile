FROM ghcr.io/astral-sh/uv:0.12.0 AS uv
FROM python:3.12-slim-bookworm AS engine
RUN apt-get update && apt-get install -y --no-install-recommends \
    cmake g++ libboost-chrono-dev libboost-date-time-dev libboost-filesystem-dev \
    libboost-iostreams-dev libboost-regex-dev libboost-system-dev libboost-thread-dev \
    libbz2-dev libopenal-dev libsdl2-dev ninja-build patch pkg-config zlib1g-dev \
    && rm -rf /var/lib/apt/lists/*
ADD --checksum=sha256:260cc8fcfa5a0aa2e667d255f1124503a0c05b9fe7560ebb434e02af38d8a3d0 \
    https://codeload.github.com/Farama-Foundation/ViZDoom/tar.gz/53d758a64f113ef3ef8f67bea5b4b717e51e1c0a /vizdoom.tar.gz
COPY docker/vizdoom-1.3.2.patch /vizdoom.patch
RUN mkdir /source && tar -xzf /vizdoom.tar.gz -C /source --strip-components=1 \
    && sed -i 's/\r$//' \
        /source/src/vizdoom/src/d_net.h /source/src/vizdoom/src/g_game.cpp /source/src/vizdoom/src/i_net.h /source/src/vizdoom/src/p_mobj.cpp \
    && patch --batch --forward --fuzz=0 -d /source -p1 < /vizdoom.patch \
    && cmake -G Ninja -S /source -B /build -DBUILD_PYTHON=OFF -DCMAKE_BUILD_TYPE=Release \
    && cmake --build /build --target vizdoom --parallel 4

FROM python:3.12-slim-bookworm AS runtime
COPY --from=uv /uv /usr/local/bin/uv
RUN apt-get update && apt-get install -y --no-install-recommends \
    libboost-thread1.74.0 libgl1 libgomp1 libsdl2-2.0-0 libopenal1 \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
COPY src ./src
RUN uv sync --locked --no-dev --no-editable --no-cache \
    && stock=$(/app/.venv/bin/python -B -c 'import vizdoom; print(vizdoom.exe_path)') \
    && digest=$(sha256sum "$stock") \
    && printf '%s\n' "${digest%% *}" > "${stock%/*}/vizdoom-stock.sha256" \
    && rm "$stock"
COPY --from=engine /build/bin/vizdoom /app/.venv/lib/python3.12/site-packages/vizdoom/vizdoom-battle
ENV PATH="/app/.venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 \
    BATTLE_VIZDOOM_PATH=/app/.venv/lib/python3.12/site-packages/vizdoom/vizdoom-battle
USER 10001:10001
ENTRYPOINT ["python"]

FROM runtime AS random-agent
ENTRYPOINT ["python", "-m", "vizdoom_battle.agent_runner"]
