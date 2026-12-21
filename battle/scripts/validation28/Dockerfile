FROM vizdoom-battle:issue26 AS probe
COPY native.py /app/native.py
COPY fixture.py /app/fixture.py
COPY actions-*.json /app/
ENTRYPOINT ["python", "/app/fixture.py", "server"]
