FROM vizdoom-battle:issue26 AS trace-server
COPY fixture.py /app/fixture.py
ENTRYPOINT ["python", "/app/fixture.py", "server"]

FROM vizdoom-battle:issue26 AS custom-agent
COPY fixture.py /app/fixture.py
ENTRYPOINT ["python", "/app/fixture.py"]
