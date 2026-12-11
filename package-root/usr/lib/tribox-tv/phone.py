"""Temporary same-network phone input for the Trit Browser address bar."""

from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import IPv4Address
import json
import secrets
import socket
from threading import Thread


def lan_ip(preferred):
    if preferred:
        return str(IPv4Address(preferred))
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route:
        route.connect(("1.1.1.1", 80))
        address = route.getsockname()[0]
    if IPv4Address(address).is_loopback:
        raise OSError("No LAN address")
    return address


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(4)
        super().setup()

    def log_message(self, *_):
        return

    def reply(self, code, body=b"", mime="text/plain; charset=utf-8"):
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/" and self.headers.get("Host") == self.server.expected_host:
            self.reply(200, self.server.page, "text/html; charset=utf-8")
        else:
            self.reply(404)

    def do_POST(self):
        server = self.server
        token = self.headers.get("X-Tribox-Token", "")
        if self.path != "/type":
            self.reply(404)
            return
        if (self.headers.get("Host") != server.expected_host
                or self.headers.get("Origin") != "http://" + server.expected_host
                or not secrets.compare_digest(token.encode("utf-8"), server.token.encode("ascii"))):
            self.reply(403)
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 1 <= size <= 12_500:
                self.reply(413)
                return
            event = json.loads(self.rfile.read(size))
            action, value = event["action"], event["value"]
            if action not in ("edit", "open") or not isinstance(value, str) or len(value) > 2048:
                raise ValueError
        except (ValueError, TypeError, KeyError, OSError):
            self.reply(400)
            return
        server.notify(server.token, action, value)
        self.reply(204)


class PhonePairing:
    def __init__(self, notify, preferred, page):
        source = page.read_bytes()
        address = lan_ip(preferred)
        self.token = secrets.token_urlsafe(18)
        self.server = ThreadingHTTPServer((address, 0), Handler)
        self.server.expected_host = f"{address}:{self.server.server_port}"
        self.server.page = source
        self.server.notify = notify
        self.server.token = self.token
        self.url = f"http://{self.server.expected_host}/#{self.token}"
        self.thread = Thread(
            target=partial(self.server.serve_forever, poll_interval=0.2),
            name="tribox-phone",
            daemon=True,
        )
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
