"""Shared test helpers (http); no tests are defined here."""
from contextlib import contextmanager
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import patch


class StalledBody(BytesIO):
    def read(self, size=-1):
        raise TimeoutError("Socket timed out while reading the response body")


class HttpSocket:
    def __init__(self, handler, application):
        self.handler, self.application = handler, application
        self.sent = BytesIO()

    def sendall(self, data):
        self.sent.write(data)

    def makefile(self, *args):
        reply = BytesIO()
        peer = SimpleNamespace(makefile=lambda *args: BytesIO(self.sent.getvalue()), sendall=reply.write)
        self.handler(peer, ("127.0.0.1", 12345), self.application)
        stream = StalledBody if getattr(self.application, "stall_body", False) else BytesIO
        return stream(reply.getvalue())

    def close(self):
        pass


@contextmanager
def transport(**hosts):
    def connect(connection):
        handler, attributes = hosts[connection.host]
        connection.sock = HttpSocket(handler, SimpleNamespace(**attributes))

    with (patch.object(HTTPConnection, "connect", connect),
          patch("urllib.request.proxy_bypass", return_value=True)):
        yield


class FixtureHandler(BaseHTTPRequestHandler):
    def respond(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length) if length else b""
        self.server.requests.append((self.command, self.path, self.headers.get("Authorization"), body))
        status, headers, content = self.server.routes[self.path]
        self.send_response(status)
        for key, value in headers.items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(content)

    do_GET = do_POST = respond

    def log_message(self, *args):
        pass
