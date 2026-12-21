#!/usr/bin/env bash
set -euo pipefail
# Run from the repository root. Only explicit source/probe files enter the context.
stage=battle/artifacts/issue35-release-build
mkdir -p "$stage/src"
tar -C battle/src --exclude=__pycache__ --exclude='*.pyc' -cf - vizdoom_battle | tar -C "$stage/src" -xf -
cp battle/scripts/validation35/probe.py "$stage/probe.py"
cat > "$stage/Dockerfile" <<'DOCKERFILE'
FROM vizdoom-battle:issue26 AS updated
COPY src/vizdoom_battle/ /app/.venv/lib/python3.12/site-packages/vizdoom_battle/
ENTRYPOINT ["python"]
FROM updated AS measured
COPY probe.py /validation/probe.py
ENTRYPOINT ["python", "/validation/probe.py", "server"]
DOCKERFILE
docker build --pull=false --target updated -t vizdoom-battle:issue35 "$stage"
docker build --pull=false --target measured -t vizdoom-startup-after:issue35 "$stage"
docker build --pull=false -t vizdoom-startup-before:issue35 battle/scripts/validation35
