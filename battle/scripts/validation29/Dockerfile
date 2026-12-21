FROM vizdoom-battle:issue26 AS server
COPY server.py /app/server.py
COPY codec.py /app/codec.py
ENTRYPOINT ["python", "/app/server.py"]

FROM vizdoom-battle:issue26 AS agent
ARG MODE=visual
COPY agent.py /app/agent.py
ENV VALIDATION_MODE=$MODE
ENTRYPOINT ["python", "/app/agent.py"]
