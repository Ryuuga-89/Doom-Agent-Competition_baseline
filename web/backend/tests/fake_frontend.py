"""HTTP and WebSocket client for Gateway tests."""

import asyncio
from http.client import HTTPConnection
import json

from websockets.asyncio.client import connect


class Frontend:
    def __init__(self, port):
        self.host = f"127.0.0.1:{port}"
        self.origin = f"http://{self.host}"
        self.cookie = ""

    async def http(self, method, path, *, body=None, headers=None):
        def call():
            conn = HTTPConnection(self.host, timeout=5)
            try:
                conn.request(method, path, body, {
                    "Origin": self.origin, "Cookie": self.cookie,
                    "Content-Type": "application/json", **(headers or {}),
                })
                response = conn.getresponse()
                data = response.read()
                return response.status, dict(response.getheaders()), json.loads(data) if data else None
            finally:
                conn.close()
        return await asyncio.to_thread(call)

    async def session(self, key):
        status, headers, _ = await self.http("POST", "/api/session", headers={"Authorization": f"Bearer {key}"})
        assert status == 201, status
        self.cookie = headers["set-cookie"].split(";", 1)[0]

    async def start(self):
        status, _, result = await self.http("POST", "/api/matches", body='{"agent_id":"random","seed":42}')
        assert status == 202, (status, result)
        return result["id"]

    def ws(self, match, channel, *, origin=None, cookie=None, **kwargs):
        return connect(f"ws://{self.host}/ws/matches/{match}/{channel}",
                       origin=self.origin if origin is None else origin,
                       additional_headers={"Cookie": self.cookie if cookie is None else cookie},
                       compression=None, open_timeout=5, close_timeout=1, **kwargs)


def state(generation, seq, **changes):
    return json.dumps(dict(generation=generation, seq=seq, active=True, keys=[], attack=False,
                           dx=0, weapon=0) | changes)
