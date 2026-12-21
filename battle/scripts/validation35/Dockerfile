ARG BASE=vizdoom-battle:issue26
FROM ${BASE}
COPY probe.py /validation/probe.py
ENTRYPOINT ["python", "/validation/probe.py", "server"]
