"""Bound the HTTP connections that precede WebSocket authentication as well."""

from uvicorn.protocols.http.h11_impl import H11Protocol


class BoundedHTTPProtocol(H11Protocol):
    def connection_made(self, transport):
        super().connection_made(transport)
        # Uvicorn's request concurrency check happens after WebSocket upgrade.
        # Enforce the same cap before headers/auth, including idle connections.
        self.header_deadline = self.loop.call_later(2, transport.close)
        if len(self.connections) > self.limit_concurrency:
            transport.close()

    def handle_events(self):
        super().handle_events()
        if self.scope is not None:
            self.header_deadline.cancel()

    def connection_lost(self, exc):
        self.header_deadline.cancel()
        super().connection_lost(exc)
