"""Paired same-network controls for the Tribox launcher and browser."""

from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import IPv4Address
from pathlib import Path
import json
import re
import secrets
import socket
import subprocess
from threading import Thread

from store import APP_ID
from remote_input import valid_control


def lan_ip(preferred):
    if preferred:
        return str(IPv4Address(preferred))
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route:
            route.connect(("1.1.1.1", 80))
            address = IPv4Address(route.getsockname()[0])
        if not (address.is_loopback or address.is_link_local or address.is_unspecified):
            return str(address)
    except OSError:
        pass
    # A home LAN can still work when the router has no default route.
    try:
        links = json.loads(subprocess.check_output(
            ["ip", "-j", "-d", "-4", "address", "show", "up"], timeout=3
        ))
        for link in links:
            interface = Path("/sys/class/net", link["ifname"], "device")
            if link.get("link_type") != "ether" or not interface.exists():
                continue
            for info in link.get("addr_info", []):
                address = IPv4Address(info["local"])
                if info.get("scope") == "global" and not address.is_link_local:
                    return str(address)
    except (KeyError, ValueError, OSError, subprocess.SubprocessError) as error:
        raise OSError("Could not read the LAN address") from error
    raise OSError("No LAN address")


NAVIGATION = frozenset(("up", "down", "left", "right", "select", "back"))


APP_TILE_MARKUP = re.compile(r'<nav class="apps" aria-label="Apps">.*?</nav>', re.DOTALL)
ASSETS = {
    "/screen.css": ("screen.css", "text/css; charset=utf-8"),
    "/phone.css": ("phone.css", "text/css; charset=utf-8"),
    "/phone.js": ("phone.js", "text/javascript; charset=utf-8"),
    "/wordmark.png": ("wordmark.png", "image/png"),
    "/gears.jpg": ("gears.jpg", "image/jpeg"),
}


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
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; object-src 'none'; frame-ancestors 'none'; "
                         "base-uri 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(body)

    def authorized(self):
        token = self.headers.get("X-Tribox-Token", "")
        return secrets.compare_digest(token.encode("utf-8"), self.server.token.encode("ascii"))

    def do_GET(self):
        server = self.server
        if self.headers.get("Host") != server.expected_host:
            self.reply(404)
        elif self.path == "/":
            self.reply(200, server.page, "text/html; charset=utf-8")
        elif self.path in server.assets:
            data, mime = server.assets[self.path]
            self.reply(200, data, mime)
        elif self.path == "/state":
            if self.authorized():
                app = server.active_app
                store, update = server.controls
                state = {"app": app, "update": update}
                if server.input_ready is not None:
                    state["inputReady"] = server.input_ready
                if app == "store":
                    state["store"] = store
                body = json.dumps(state).encode("ascii")
                self.reply(200, body, "application/json")
            else:
                self.reply(403)
        else:
            self.reply(404)

    def do_POST(self):
        server = self.server
        if self.path != "/control":
            self.reply(404)
            return
        if (self.headers.get("Host") != server.expected_host
                or self.headers.get("Origin") != "http://" + server.expected_host
                or not self.authorized()):
            self.reply(403)
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 1 <= size <= 12_500:
                self.reply(413)
                return
            event = json.loads(self.rfile.read(size))
            action, value = event["action"], event["value"]
            if not isinstance(value, str) or len(value) > 2048:
                raise ValueError
            if action == "app":
                if value not in server.apps:
                    raise ValueError
            elif action == "navigate":
                if value not in NAVIGATION:
                    raise ValueError
            elif action in ("pointer", "key", "type"):
                if not valid_control(action, value):
                    raise ValueError
            elif action == "store-search":
                if len(value) > 160 or "\x00" in value:
                    raise ValueError
            elif action in ("home", "check-update"):
                if value:
                    raise ValueError
            elif action in ("store-install", "store-open"):
                if len(value) > 70 or not APP_ID.fullmatch(value):
                    raise ValueError
            elif action not in ("edit", "open", "queue-video") or "\x00" in value:
                raise ValueError
        except (ValueError, TypeError, KeyError, OSError):
            self.reply(400)
            return
        server.notify(server.token, action, value)
        self.reply(204)


class PhonePairing:
    def __init__(self, notify, address, ui):
        source = (ui / "phone.html").read_text(encoding="utf-8")
        launcher = (ui / "index.html").read_text(encoding="utf-8")
        tiles = APP_TILE_MARKUP.search(launcher)
        if tiles is None:
            raise ValueError("The launcher app tiles are missing")
        markup = tiles.group()
        self.address = address
        assets = {path: ((ui / name).read_bytes(), mime)
                  for path, (name, mime) in ASSETS.items()}
        for icon in (ui / "store-icons").glob("*.png"):
            assets["/store-icons/" + icon.name] = (icon.read_bytes(), "image/png")
        self.token = secrets.token_urlsafe(18)
        self.server = ThreadingHTTPServer((address, 0), Handler)
        self.server.expected_host = f"{address}:{self.server.server_port}"
        self.server.page = source.replace("<!-- app tiles -->", markup).encode("utf-8")
        self.server.assets = assets
        self.server.apps = frozenset(re.findall(r'data-app="([a-z-]+)"', markup))
        self.server.active_app = "home"
        self.server.controls = (None, None)
        self.server.input_ready = None
        self.server.notify = notify
        self.server.token = self.token
        self.url = f"http://{self.server.expected_host}/#{self.token}"
        self.thread = Thread(
            target=partial(self.server.serve_forever, poll_interval=0.2),
            name="tribox-phone",
            daemon=True,
        )
        self.thread.start()

    def set_active_app(self, app):
        self.server.active_app = app

    def set_input_ready(self, ready):
        self.server.input_ready = bool(ready)

    def set_controls(self, store, update):
        self.server.controls = (store, update)

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
