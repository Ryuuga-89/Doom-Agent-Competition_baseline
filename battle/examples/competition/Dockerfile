ARG BATTLE_IMAGE=doom-competition-server:local
FROM scratch AS submission
COPY --chmod=0644 agent.py /agent.py

FROM ${BATTLE_IMAGE} AS competition-runner
ENV PYTHONPATH=/submission
ENTRYPOINT ["python", "-m", "vizdoom_battle.agent_runner", "--agent-module", "agent"]

FROM competition-runner AS local-zip-agent
USER root
RUN apt-get update && apt-get install -y --no-install-recommends libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.txt /opt/dac-requirements.txt
RUN uv pip install --python /app/.venv/bin/python --no-build --torch-backend=cpu \
    --requirement /opt/dac-requirements.txt
COPY . /submission/
RUN chmod -R a+rX /submission
ENV HOME=/tmp
USER 10001:10001
ENTRYPOINT ["python", "-P", "-m", "vizdoom_battle.agent_runner", "--agent-module", "agent"]

FROM competition-runner AS submission-agent
COPY --from=submission / /submission/

FROM submission-agent AS cnn-agent
USER root
ARG TORCHVISION_SHA256=5f46c7ac7f00a065cb40bfb1e1bfc4ba16a35f5d46b3fe70cca6b3cea7f822f7
RUN uv pip install --python /app/.venv/bin/python \
    --index https://download.pytorch.org/whl/cpu 'torch==2.5.1+cpu' \
    "torchvision @ https://download-r2.pytorch.org/whl/cpu/torchvision-0.20.1%2Bcpu-cp312-cp312-linux_x86_64.whl#sha256=${TORCHVISION_SHA256}"
COPY --chmod=0644 cnn_agent.py /submission/agent.py
USER 10001:10001
