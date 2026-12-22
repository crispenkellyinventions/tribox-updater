#!/usr/bin/python3
"""The fullscreen Tribox window and its separate web browsing view."""

from base64 import b64encode
from configparser import ConfigParser
from io import BytesIO
import json
import logging
import os
from pathlib import Path
import subprocess
from threading import Thread
import sys
from urllib.parse import quote_plus, urlsplit

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("WebKit2", "4.1")
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk, WebKit2
import qrcode

from first_run import FirstRun
from phone import PhonePairing, lan_ip
from remote_input import RemoteInput
from settings_panel import SettingsPanel
from store import (
    APP_CATALOG, APP_RAW, APP_REPOSITORY, CHROME, MAX_CATALOG, CatalogError, app_package,
    fetch_catalog, installed_versions, parse_catalog, request_install, request_update,
)
from updater import atomic_text, is_newer

ROOT = Path(__file__).resolve().parent
HOME_PAGE = (ROOT / "ui" / "index.html").as_uri()
DATA = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "tribox-tv"
CACHE = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "tribox-tv"
SETTINGS = Path(os.environ.get("TRIBOX_CONFIG", "/etc/tribox-tv/launcher.ini"))
BUILD_VERSION = ROOT / "version.txt"
IMAGE_SETUP_DONE = Path("/var/lib/tribox-tv/image-setup-complete")
READY_VERSION = Path("/var/lib/tribox-updater/ready-version")


def is_web_url(address, max_length=2048):
    if not isinstance(address, str) or len(address) > max_length:
        return False
    if any(character.isspace() or ord(character) < 32 for character in address):
        return False
    try:
        url = urlsplit(address)
        return (url.scheme in ("http", "https") and bool(url.hostname)
                and url.username is None and url.password is None
                and (url.port is None or url.port > 0))
    except ValueError:
        return False


def resolve_video_page(address):
    # Select one stream with both video and audio for the HTML video player.
    try:
        result = subprocess.run(
            ["/usr/bin/yt-dlp", "--ignore-config", "--no-playlist", "--socket-timeout", "8",
             "--skip-download", "--get-url", "--format",
             "best[ext=mp4][protocol^=http][protocol!*=dash]/best[protocol^=http][protocol!*=dash]/best[protocol^=m3u8]",
             "--", address],
            check=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", timeout=25,
        )
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return None
    stream = result.stdout.strip()
    return stream if is_web_url(stream, max_length=16384) else None


def browser_address(text):
    text = text.strip()
    if not text or len(text) > 2048:
        return None
    if is_web_url(text):
        return text
    if any(character.isspace() for character in text):
        return "https://duckduckgo.com/?q=" + quote_plus(text)
    host = text.split("/", 1)[0]
    candidate = "https://" + text
    if ("." in host or host == "localhost" or host.startswith("[")
            or host.startswith("localhost:")) and is_web_url(candidate):
        return candidate
    if urlsplit_scheme(text):
        return None
    return "https://duckduckgo.com/?q=" + quote_plus(text)


def urlsplit_scheme(text):
    return ":" in text.split("/", 1)[0]


def read_queue(path):
    try:
        if path.stat().st_size > 40 * (2048 * 4 + 4) + 2:
            return []
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return [address for address in data[:40] if is_web_url(address)]
    except (OSError, ValueError, RecursionError):
        pass
    return []


def entry_button(label, callback):
    button = Gtk.Button(label=label)
    button.connect("clicked", callback)
    return button


DIRECTIONS = {"up": (0, -1), "down": (0, 1), "left": (-1, 0), "right": (1, 0)}


def native_controls(parent):
    for child in parent.get_children():
        if not (child.get_visible() and child.is_sensitive() and child.get_mapped()):
            continue
        if isinstance(child, (Gtk.Button, Gtk.Entry, Gtk.ComboBox)):
            if min(child.get_allocated_width(), child.get_allocated_height()) > 1:
                yield child
        elif isinstance(child, Gtk.Container):
            yield from native_controls(child)


def focus_native(window, controls, command):
    controls = list(controls)
    if not controls:
        return
    focus = window.get_focus()
    current = next((widget for widget in controls if focus is not None
                    and (focus == widget or focus.is_ancestor(widget))), None)
    if current is None:
        controls[0].grab_focus()
        return
    if command == "select":
        if isinstance(current, Gtk.Button):
            current.clicked()
        elif isinstance(current, Gtk.Entry):
            current.activate()
        return

    def bounds(widget):
        left, top = widget.translate_coordinates(window, 0, 0)
        return left, top, widget.get_allocated_width(), widget.get_allocated_height()

    x, y = DIRECTIONS[command]
    left, top, width, height = bounds(current)
    best, best_score = current, float("inf")
    for widget in controls:
        other_left, other_top, other_width, other_height = bounds(widget)
        dx = other_left + other_width / 2 - left - width / 2
        dy = other_top + other_height / 2 - top - height / 2
        forward = dx * x + dy * y
        if forward <= 1:
            continue
        aligned = (other_top < top + height and other_top + other_height > top if x
                   else other_left < left + width and other_left + other_width > left)
        score = forward + abs(dx * y + dy * x) * (1 if aligned else 3)
        if score < best_score:
            best, best_score = widget, score
    best.grab_focus()
    viewport = best.get_ancestor(Gtk.Viewport)
    if viewport:
        _, offset = best.translate_coordinates(viewport.get_child(), 0, 0)
        viewport.get_vadjustment().clamp_page(offset, offset + best.get_allocated_height())


class Tribox:
    def __init__(self):
        self.settings = ConfigParser(interpolation=None)
        self.settings.read(SETTINGS)
        self.idle_seconds = min(3600, max(5, self.settings.getint("launcher", "idle_seconds", fallback=45)))
        self.jukebox_url = self.settings.get("launcher", "jukebox_url", fallback="")
        self.phone_enabled = self.settings.getboolean("browser", "phone_pairing", fallback=True)
        self.phone_ip = self.settings.get("browser", "phone_ip", fallback="")
        self.store_repo = self.settings.get("store", "repository", fallback=APP_REPOSITORY)
        self.store_path = self.settings.get("store", "catalog_path", fallback=APP_CATALOG)
        self.store_can_install = (self.store_repo.casefold() == APP_REPOSITORY.casefold()
                                  and self.store_path == APP_CATALOG)
        self.store_busy = False
        self.catalog = parse_catalog((ROOT / "catalog.json").read_bytes())
        self.store_cache = DATA / "store-catalog.json"
        if self.store_can_install:
            try:
                with self.store_cache.open("rb") as cached:
                    self.catalog = parse_catalog(cached.read(MAX_CATALOG + 1))
            except FileNotFoundError:
                pass
            except (OSError, CatalogError):
                logging.warning("Could not use the saved Trit Store catalog.")
        self.store_versions = installed_versions()
        self.store_installing = None
        self.store_status = "Showing the catalog included with this update."
        self.store_player = None
        self.remote_input = None
        self.phone_store_state = None
        self.running_version = BUILD_VERSION.read_text(encoding="ascii").strip()
        self.reload_on_update = os.environ.get("TRIBOX_RELAUNCH_ON_UPDATE") == "yes"
        self.update_busy = False
        self.update_status = f"Tribox {self.running_version}"
        self.pairing = None
        self.pair_qr = None
        self.view_app = None
        self.active_app = "home"
        self.fullscreen = "--windowed" not in sys.argv
        self.queue_path = DATA / "queue.json"
        self.order_path = DATA / "app-order.json"
        try:
            order = json.loads(self.order_path.read_text(encoding="utf-8"))
            self.app_order = order if isinstance(order, list) and all(isinstance(x, str) for x in order) else []
        except (OSError, ValueError):
            self.app_order = []
        self.browser_ready = False
        self.queue = read_queue(self.queue_path)

        css = Gtk.CssProvider()
        css.load_from_path(str(ROOT / "browser.css"))
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
        self.window = Gtk.Window(title="Tribox")
        self.window.set_name("tribox")
        self.window.set_default_size(1280, 720)
        self.window.connect("destroy", self.on_destroy)
        self.window.connect("key-press-event", self.on_key)
        self.stack = Gtk.Stack()
        self.window.add(self.stack)

        self.video_resolution_busy = False
        self.pending_video_resolution = None
        ui_context = WebKit2.WebContext.new_ephemeral()
        self.ui = WebKit2.WebView.new_with_context(ui_context)
        self.ui.set_background_color(Gdk.RGBA(0.04, 0.04, 0.05, 1))
        ui_settings = self.ui.get_settings()
        ui_settings.set_media_playback_requires_user_gesture(False)
        ui_settings.set_javascript_can_open_windows_automatically(False)
        ui_settings.set_allow_universal_access_from_file_urls(False)
        self.ui.connect("decide-policy", self.ui_policy)
        self.ui.connect("web-process-terminated", self.on_ui_crash)
        messages = self.ui.get_user_content_manager()
        messages.connect("script-message-received::tribox", self.on_message)
        messages.register_script_message_handler("tribox")
        self.stack.add_named(self.ui, "launcher")

        self.browser_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.stack.add_named(self.browser_box, "web")
        self.make_browser_toolbar()
        self.stack.set_visible_child_name("launcher")
        self.profile_path = DATA / "owner.json"
        self.setup = None
        self.settings_panel = None
        if not self.profile_path.is_file() and not IMAGE_SETUP_DONE.is_file():
            self.setup = FirstRun(self.profile_path, self.finish_setup)
            self.stack.add_named(self.setup, "first-run")
            self.stack.set_visible_child_name("first-run")
        self.window.show_all()
        self.flash.hide()
        self.pair_panel.hide()
        if not self.phone_enabled:
            self.phone_button.hide()
        if self.fullscreen:
            self.window.fullscreen()
        if self.setup is None:
            self.start_launcher()
        if self.reload_on_update:
            GLib.timeout_add_seconds(10, self.check_for_installed_update)

    def finish_setup(self):
        self.stack.set_visible_child_name("launcher")
        self.stack.remove(self.setup)
        self.setup = None
        self.start_launcher()

    def start_launcher(self):
        self.ui.load_uri(HOME_PAGE)
        if self.phone_enabled:
            self.ensure_remote_input()
            self.update_pairing()
            GLib.timeout_add_seconds(10, self.update_pairing)

    def ensure_remote_input(self):
        if self.remote_input is None:
            try:
                self.remote_input = RemoteInput()
            except Exception as error:
                # Optional evdev devices may raise UInputError before the seat is ready.
                logging.warning('Virtual remote input unavailable: %s', error)
        if self.pairing:
            self.pairing.set_input_ready(self.remote_input is not None)
        return self.remote_input

    def make_browser_toolbar(self):
        bar = Gtk.Box(spacing=7)
        bar.get_style_context().add_class("topbar")
        self.browser_box.pack_start(bar, False, False, 0)
        bar.pack_start(entry_button("‹ Home", self.go_home), False, False, 0)
        self.back = entry_button("←", lambda *_: self.browser.go_back())
        self.back.set_sensitive(False)
        self.back.set_tooltip_text("Back")
        self.forward = entry_button("→", lambda *_: self.browser.go_forward())
        self.forward.set_sensitive(False)
        self.forward.set_tooltip_text("Forward")
        self.refresh = entry_button("↻", lambda *_: self.browser.reload())
        self.refresh.set_sensitive(False)
        self.refresh.set_tooltip_text("Reload")
        for button in (self.back, self.forward, self.refresh):
            bar.pack_start(button, False, False, 0)
        self.app_title = Gtk.Label(label="Trit Browser")
        self.app_title.get_style_context().add_class("app-title")
        bar.pack_start(self.app_title, False, False, 3)
        self.address = Gtk.Entry()
        self.address.set_max_length(2048)
        self.address.set_placeholder_text("Enter an address or search")
        self.address.connect("activate", self.on_address)
        bar.pack_start(self.address, True, True, 0)
        self.address_go = entry_button("Go", lambda *_: self.on_address(self.address))
        bar.pack_start(self.address_go, False, False, 0)
        self.phone_button = entry_button("Remote", self.toggle_pairing)
        self.phone_button.set_tooltip_text("Show the phone remote QR code")
        bar.pack_start(self.phone_button, False, False, 0)
        self.browser_progress = Gtk.ProgressBar()
        self.browser_box.pack_start(self.browser_progress, False, False, 0)
        self.browser_progress.set_no_show_all(True)

        self.flash = Gtk.Label(xalign=0)
        self.flash.set_line_wrap(True)
        self.flash.get_style_context().add_class("notice")
        self.browser_box.pack_start(self.flash, False, False, 0)
        self.flash.set_no_show_all(True)

        self.pair_panel = Gtk.Box(spacing=18)
        self.pair_panel.get_style_context().add_class("pair-panel")
        self.pair_image = Gtk.Image()
        self.pair_panel.pack_start(self.pair_image, False, False, 0)
        self.pair_instructions = Gtk.Label(xalign=0)
        self.pair_instructions.set_line_wrap(True)
        self.pair_panel.pack_start(self.pair_instructions, True, True, 0)
        self.pair_close = entry_button("Close", self.hide_pair_panel)
        self.pair_panel.pack_end(self.pair_close, False, False, 0)
        self.browser_box.pack_start(self.pair_panel, False, False, 0)
        self.pair_panel.show_all()
        self.pair_panel.set_no_show_all(True)

    def create_browser(self):
        context_storage = WebKit2.WebsiteDataManager(
            base_data_directory=str(DATA / "browser"),
            base_cache_directory=str(CACHE / "browser"),
        )
        context = WebKit2.WebContext.new_with_website_data_manager(context_storage)
        context.connect("download-started", lambda _, download: download.cancel())
        self.browser = WebKit2.WebView.new_with_context(context)
        self.browser.set_background_color(Gdk.RGBA(0.05, 0.06, 0.07, 1))
        self.browser.get_settings().set_javascript_can_open_windows_automatically(False)
        self.browser.connect("decide-policy", self.browser_policy)
        self.browser.connect("permission-request", self.deny_permission)
        self.browser.connect("load-failed", self.on_load_failed)
        self.browser.connect("notify::estimated-load-progress", self.on_load_progress)
        self.browser.connect("load-changed", self.on_load_changed)
        self.browser_box.pack_end(self.browser, True, True, 0)
        self.browser.show()
        self.browser_ready = True

    def ui_script(self, script):
        self.ui.evaluate_javascript(script, -1, None, None, None, None)

    def ui_policy(self, _view, decision, decision_type):
        if decision_type == WebKit2.PolicyDecisionType.NEW_WINDOW_ACTION:
            decision.ignore()
            return True
        if decision_type == WebKit2.PolicyDecisionType.NAVIGATION_ACTION:
            uri = decision.get_navigation_action().get_request().get_uri()
            if uri != HOME_PAGE:
                decision.ignore()
                return True
        return False

    def on_ui_crash(self, _view, reason):
        logging.error("Launcher web process ended: %s", reason)
        self.window.destroy()

    def on_message(self, _manager, result):
        if self.ui.get_uri() != HOME_PAGE:
            return
        try:
            message = json.loads(result.get_js_value().to_string())
            action, data = message["action"], message.get("data")
        except (ValueError, TypeError, KeyError, AttributeError):
            return
        if action == "home-visible":
            if Path("/run/tribox-tv").is_dir():
                Path("/run/tribox-tv/visible").touch()
            return
        if action == "ready":
            settings = {"idleSeconds": self.idle_seconds, "queue": self.queue, "catalog": self.store_items(),
                        "phoneEnabled": self.phone_enabled, "phoneQr": self.pair_qr, "appOrder": self.app_order}
            self.ui_script("window.tribox.initialize(" + json.dumps(settings, ensure_ascii=True) + ")")
            self.render_store()
        elif action == "open":
            self.open_app(data)
        elif action == "home":
            self.go_home()
        elif action == "app-order" and isinstance(data, list) and len(data) <= 104:
            allowed = {"jukebox", "browser", "settings", "store"} | {app["id"] for app in self.catalog}
            if all(isinstance(app, str) and app in allowed for app in data) and len(set(data)) == len(data):
                try:
                    DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
                    atomic_text(self.order_path, json.dumps(data), 0o600)
                    self.app_order = data
                except OSError:
                    logging.exception("Could not save the app order")
        elif action == "store-refresh":
            self.refresh_store()
        elif action == "store-install":
            self.install_store_app(data)
        elif action == "store-open":
            self.open_store_app(data)
        elif action == "resolve-video" and isinstance(data, dict):
            request_id, address = data.get("id"), data.get("address")
            if type(request_id) is int and 0 < request_id < 2**53 and is_web_url(address):
                self.pending_video_resolution = (request_id, address)
                self.start_video_resolution()
        elif action == "queue" and isinstance(data, list) and len(data) <= 40:
            if all(is_web_url(address) for address in data):
                self.save_queue(data)

    def set_active_app(self, app):
        self.active_app = app
        if self.pairing:
            self.pairing.set_active_app(app)

    def open_app(self, app):
        if app not in ("browser", "jukebox", "settings", "store") or app == self.active_app:
            return
        if self.active_app != "home":
            self.go_home()
        if app == "browser":
            self.open_browser("browser")
        elif app == "jukebox":
            if is_web_url(self.jukebox_url):
                self.open_browser("jukebox")
            else:
                self.ui_script("window.tribox.showJukebox()")
        elif app == "settings":
            if self.settings_panel is None:
                self.settings_panel = SettingsPanel(
                    self.go_home, self.update_pairing if self.phone_enabled else lambda: None,
                    self.check_for_updates, self.running_version,
                )
                self.stack.add_named(self.settings_panel, "settings")
                self.settings_panel.show_all()
            self.ui_script("window.tribox.suspendHome()")
            self.view_app = "settings"
            self.stack.set_visible_child_name("settings")
            self.settings_panel.show_update(self.update_status, self.update_busy or bool(self.store_installing))
            self.settings_panel.open()
        elif app == "store":
            self.ui_script("window.tribox.showStore()")
            self.refresh_store()
        self.set_active_app(app)

    def update_is_ready(self):
        try:
            ready = READY_VERSION.read_text(encoding="ascii").strip()
            return bool(ready and ready != self.running_version
                        and ready == BUILD_VERSION.read_text(encoding="ascii").strip())
        except (OSError, UnicodeError):
            return False

    def check_for_installed_update(self, once=False):
        if (self.reload_on_update and self.setup is None and self.active_app == "home"
                and self.view_app is None and not self.update_busy and not self.store_installing
                and self.update_is_ready()):
            self.window.destroy()
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_REMOVE if once else GLib.SOURCE_CONTINUE

    def check_for_updates(self, *_):
        if self.update_busy or self.store_installing:
            return
        if self.update_is_ready():
            self.finish_update_check(True, self.update_status)
            return
        self.update_busy = True
        self.update_status = "Checking for Tribox updates…"
        self.render_store()
        Thread(target=self.run_update_check, name="tribox-update-check", daemon=True).start()

    def run_update_check(self):
        success, message = request_update()
        GLib.idle_add(self.finish_update_check, success, message)

    def finish_update_check(self, success, message):
        self.update_busy = False
        ready = success and self.update_is_ready()
        self.update_status = "Update installed. Select Home to apply it." if ready else message
        self.render_store()
        if (ready and self.reload_on_update and self.active_app in ("home", "settings")
                and not (self.settings_panel and self.settings_panel.dialog)):
            self.go_home()
        return GLib.SOURCE_REMOVE

    def refresh_store(self):
        if self.store_busy or self.store_installing:
            return
        if not self.store_repo:
            self.render_store("Showing the catalog included with this update.")
            return
        self.store_busy = True
        self.render_store("Checking the repository…")
        Thread(target=self.load_store, args=(self.store_versions,), name="trit-store", daemon=True).start()

    def load_store(self, previous_versions):
        versions = installed_versions()
        try:
            entries = fetch_catalog(self.store_repo, self.store_path)
            if self.store_can_install:
                try:
                    DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
                    atomic_text(self.store_cache, json.dumps({"version": 1, "apps": entries}), 0o600)
                except OSError:
                    logging.warning("Could not save the Trit Store catalog.")
            GLib.idle_add(self.show_store_update, entries, versions, previous_versions, "Catalog updated from GitHub.")
        except CatalogError as error:
            GLib.idle_add(self.show_store_update, None, versions, previous_versions,
                          str(error) + " Showing the last available catalog.")

    def show_store_update(self, entries, versions, previous_versions, message):
        self.store_busy = False
        if entries is not None:
            self.catalog = entries
        if not self.store_installing and self.store_versions is previous_versions:
            self.store_versions = versions
            self.render_store(message)
        else:
            self.render_store()
        return GLib.SOURCE_REMOVE

    def store_items(self):
        items = []
        for app in self.catalog:
            app_id = app["id"]
            item = {key: app[key] for key in ("id", "name", "description", "version")}
            if (ROOT / "ui" / "store-icons" / f"{app_id}.png").is_file():
                item["icon"] = f"store-icons/{app_id}.png"
            if self.store_can_install and "package" in app:
                current = self.store_versions.get(app_package(app_id))
                item["canInstall"] = True
                item["installedVersion"] = current
                item["hasUpdate"] = bool(current and is_newer(app["version"], current))
                if app["package"]["icon"] and "icon" not in item:
                    item["icon"] = f"{APP_RAW}/store-apps/icons/{app_id}.png"
            items.append(item)
        return items

    def render_store(self, status=None):
        if status is not None:
            self.store_status = status
        state = {"entries": self.store_items(), "status": self.store_status,
                 "busy": self.store_busy, "installing": self.store_installing, "updating": self.update_busy}
        self.phone_store_state = state
        self.publish_phone_controls()
        if self.settings_panel:
            self.settings_panel.show_update(self.update_status, self.update_busy or bool(self.store_installing))
        self.ui_script("window.tribox.updateStore(" + json.dumps(state, ensure_ascii=True) + ")")

    def find_store_app(self, app_id):
        if not self.store_can_install:
            return None
        return next((app for app in self.catalog if app["id"] == app_id and "package" in app), None)

    def install_store_app(self, app_id):
        app = self.find_store_app(app_id)
        if self.active_app != "store" or not app or self.store_installing or self.update_busy:
            return
        self.store_installing = app["id"]
        self.render_store(f'Installing {app["name"]}…')
        Thread(target=self.install_store_in_background, args=(app["id"],),
               name="trit-store-install", daemon=True).start()

    def install_store_in_background(self, app_id):
        _success, message = request_install(app_id)
        GLib.idle_add(self.finish_store_install, installed_versions(), message)

    def finish_store_install(self, versions, message):
        self.store_installing = None
        self.store_versions = versions
        self.render_store(message)
        return GLib.SOURCE_REMOVE

    def open_store_app(self, app_id):
        app = self.find_store_app(app_id)
        if (self.active_app not in ("home", "store") or not app or self.store_player
                or app_package(app["id"]) not in self.store_versions):
            return
        if not os.access(CHROME, os.X_OK):
            self.open_app("browser")
            self.browser.load_uri(app["package"]["web_url"])
            self.browser.grab_focus()
            return
        from_home = self.active_app == "home"
        profile = Path.home() / ".local" / "share" / "tribox-apps" / app["id"]
        try:
            self.store_player = subprocess.Popen(
                (CHROME, "--ozone-platform=wayland", "--no-first-run", "--no-default-browser-check", "--start-fullscreen",
                 f"--user-data-dir={profile}", f'--app={app["package"]["web_url"]}'),
            )
        except OSError:
            self.show_store_open_error(app["name"])
            return
        self.ui_script("window.tribox.suspendHome()")
        self.view_app = "store-player"
        self.set_active_app("store-player")
        GLib.timeout_add(250, self.check_store_player, self.store_player, app["name"], from_home)

    def show_store_open_error(self, name):
        self.set_active_app("store")
        self.ui_script("window.tribox.showStore()")
        self.render_store(f"{name} could not open in Chrome.")

    def check_store_player(self, process, name, from_home):
        result = process.poll()
        if result is None:
            return GLib.SOURCE_CONTINUE
        self.store_player = None
        if self.view_app == "store-player":
            self.view_app = None
            self.ui.grab_focus()
            if result:
                self.show_store_open_error(name)
            elif from_home:
                self.go_home()
            else:
                self.set_active_app("store")
        return GLib.SOURCE_REMOVE

    def close_store_player(self):
        if self.store_player and self.store_player.poll() is None:
            try:
                self.store_player.terminate()
            except ProcessLookupError:
                pass

    def start_video_resolution(self):
        if self.video_resolution_busy or self.pending_video_resolution is None:
            return
        request_id, address = self.pending_video_resolution
        self.pending_video_resolution = None
        self.video_resolution_busy = True
        Thread(target=self.resolve_video_in_background, args=(request_id, address), daemon=True).start()

    def resolve_video_in_background(self, request_id, address):
        stream = resolve_video_page(address)
        GLib.idle_add(self.finish_video_resolution, request_id, stream)

    def finish_video_resolution(self, request_id, stream):
        self.video_resolution_busy = False
        response = json.dumps([request_id, stream], ensure_ascii=True)
        self.ui_script("window.tribox.videoResolved(..." + response + ")")
        self.start_video_resolution()
        return GLib.SOURCE_REMOVE

    def save_queue(self, queue):
        self.queue = queue
        try:
            DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
            tmp = self.queue_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(queue, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.queue_path)
        except OSError:
            logging.exception("Could not save the video queue")
            self.ui_script('document.getElementById("queue-status").textContent = "The queue could not be saved."')

    def open_browser(self, app):
        if not self.browser_ready:
            self.create_browser()
        self.ui_script("window.tribox.suspendHome()")
        self.stack.set_visible_child_name("web")
        self.view_app = app
        self.flash.hide()
        self.app_title.set_text("Trit Browser" if app == "browser" else "Video Jukebox")
        self.address.set_visible(app == "browser")
        self.address_go.set_visible(app == "browser")
        self.phone_button.set_visible(app == "browser" and self.phone_enabled)
        if app == "jukebox":
            self.browser.load_uri(self.jukebox_url)
            self.browser.grab_focus()
        else:
            if self.browser.get_uri() not in (None, "about:blank"):
                self.address.set_text(self.browser.get_uri())
            else:
                self.address.set_text("")
            self.address.grab_focus()

    def go_home(self, *_):
        self.pair_panel.hide()
        self.close_store_player()
        self.set_active_app("home")
        if self.browser_ready:
            self.browser.stop_loading()
            self.browser_progress.hide()
            for button in (self.back, self.forward, self.refresh):
                button.set_sensitive(False)
            # Close the web view when returning home so a page cannot keep playing audio.
            self.browser.destroy()
            self.browser_ready = False
        self.view_app = None
        self.stack.set_visible_child_name("launcher")
        self.ui.grab_focus()
        self.ui_script("window.tribox.showHome()")
        if self.reload_on_update:
            GLib.idle_add(self.check_for_installed_update, True)

    def browser_policy(self, view, decision, decision_type):
        if decision_type not in (WebKit2.PolicyDecisionType.NAVIGATION_ACTION,
                                 WebKit2.PolicyDecisionType.NEW_WINDOW_ACTION):
            return False
        uri = decision.get_navigation_action().get_request().get_uri()
        if uri != "about:blank" and not is_web_url(uri):
            decision.ignore()
            return True
        if decision_type == WebKit2.PolicyDecisionType.NEW_WINDOW_ACTION:
            decision.ignore()
            view.load_uri(uri)
            return True
        return False

    @staticmethod
    def deny_permission(_view, request):
        request.deny()
        return True

    def on_address(self, entry):
        address = browser_address(entry.get_text())
        if address:
            self.flash.hide()
            self.pair_panel.hide()
            self.browser.load_uri(address)
            self.browser.grab_focus()
        else:
            self.notice("Enter a web address or a search.")

    def on_load_changed(self, view, event):
        uri = view.get_uri()
        if self.view_app == "browser" and uri and uri != "about:blank":
            if event in (WebKit2.LoadEvent.COMMITTED, WebKit2.LoadEvent.FINISHED):
                self.address.set_text(uri)
        self.back.set_sensitive(view.can_go_back())
        self.forward.set_sensitive(view.can_go_forward())
        self.refresh.set_sensitive(uri not in (None, "about:blank"))

    def on_load_progress(self, view, _prop):
        value = view.get_estimated_load_progress()
        self.browser_progress.set_fraction(value)
        self.browser_progress.set_visible(0 < value < 1)

    def on_load_failed(self, _view, _event, _uri, error):
        if not error.matches(WebKit2.NetworkError.quark(), WebKit2.NetworkError.CANCELLED):
            self.notice("Couldn’t open this page. Check the address or try Reload.")
        self.browser_progress.hide()
        return True

    def notice(self, message):
        self.flash.set_text(message)
        self.flash.show()

    def hide_pair_panel(self, *_):
        self.pair_panel.hide()
        self.phone_button.grab_focus()

    def toggle_pairing(self, *_):
        if self.pair_panel.get_visible():
            self.hide_pair_panel()
            return
        if not self.pairing:
            self.update_pairing()
        if self.pairing:
            self.pair_panel.show()
            self.pair_close.grab_focus()
        else:
            self.notice("Connect Tribox and your phone to the same network, then try again.")

    def update_pairing(self):
        try:
            address = lan_ip(self.phone_ip)
            if self.pairing and self.pairing.address == address:
                return GLib.SOURCE_CONTINUE
            self.close_pairing()
            self.pairing = PhonePairing(self.phone_event, address, ROOT / "ui")
            self.pairing.set_active_app(self.active_app)
            self.pairing.set_input_ready(self.ensure_remote_input() is not None)
            self.publish_phone_controls()
            code = qrcode.QRCode(box_size=4, border=4)
            code.add_data(self.pairing.url)
            pixels = BytesIO()
            code.make_image(fill_color="black", back_color="white").save(pixels, format="PNG")
            data = pixels.getvalue()
            self.pair_qr = "data:image/png;base64," + b64encode(data).decode("ascii")
            image = GdkPixbuf.PixbufLoader.new_with_type("png")
            image.write(data)
            image.close()
            self.pair_image.set_from_pixbuf(image.get_pixbuf())
            self.pair_instructions.set_text(
                "Scan with a phone on the same network to open Tribox Remote."
            )
        except (OSError, ValueError, GLib.Error) as error:
            if self.pairing:
                logging.info("Tribox Remote connection ended: %s", error)
                self.close_pairing()
        self.ui_script("window.tribox?.showPhoneQR(" + json.dumps(self.pair_qr) + ")")
        return GLib.SOURCE_CONTINUE

    def close_pairing(self):
        if self.pairing:
            self.pairing.close()
            self.pairing = None
        self.pair_qr = None
        self.pair_panel.hide()

    def phone_event(self, token, action, value):
        GLib.idle_add(self.apply_phone_event, token, action, value)

    def publish_phone_controls(self):
        if self.pairing:
            self.pairing.set_controls(self.phone_store_state, {
                "busy": self.update_busy or bool(self.store_installing), "status": self.update_status,
            })

    def apply_phone_event(self, token, action, value):
        if not self.pairing or token != self.pairing.token:
            return GLib.SOURCE_REMOVE
        dialog = self.settings_panel.dialog if self.settings_panel else None
        if action in ("pointer", "key", "type"):
            device = self.ensure_remote_input()
            if device:
                try:
                    device.handle(action, value)
                except OSError as error:
                    logging.warning("Remote input failed: %s", error)
        elif action == "navigate":
            self.navigate_phone(value, dialog)
        elif action == "check-update":
            self.check_for_updates()
        elif dialog is not None:
            if action == "home":
                dialog.response(Gtk.ResponseType.CANCEL)
                self.go_home()
        elif action == "home":
            self.go_home()
        elif action == "app":
            self.open_app(value)
        elif action == "open":
            if self.view_app != "browser":
                self.go_home()
                self.open_app("browser")
            self.address.set_text(value)
            self.on_address(self.address)
        elif action == "edit" and self.view_app == "browser":
            self.address.set_text(value)
        elif action == "store-search" and self.active_app == "store":
            self.ui_script("window.tribox.searchStore(" + json.dumps(value, ensure_ascii=True) + ")")
        elif action == "store-install":
            self.install_store_app(value)
        elif action == "store-open":
            self.open_store_app(value)
        elif action == "queue-video" and is_web_url(value):
            if self.active_app != "jukebox" or self.view_app:
                self.go_home()
                self.ui_script("window.tribox.showJukebox()")
                self.set_active_app("jukebox")
            self.ui_script("window.tribox.addVideo(" + json.dumps(value, ensure_ascii=True) + ")")
        return GLib.SOURCE_REMOVE

    def navigate_phone(self, command, dialog=None):
        if dialog is not None:
            if command == "back":
                dialog.response(Gtk.ResponseType.CANCEL)
            else:
                focus_native(dialog, (
                    dialog.get_widget_for_response(Gtk.ResponseType.CANCEL),
                    dialog.get_widget_for_response(Gtk.ResponseType.OK),
                ), command)
        elif self.view_app is None:
            self.ui.grab_focus()
            self.ui_script("window.tribox?.navigate(" + json.dumps(command) + ")")
        elif self.view_app == "store-player":
            if command == "back":
                self.go_home()
            else:
                device = self.ensure_remote_input()
                if device:
                    device.handle("key", command)
        elif self.view_app == "settings" and self.settings_panel.navigate_network(command):
            return
        elif command == "back":
            if self.pair_panel.get_visible():
                self.hide_pair_panel()
            else:
                self.go_home()
        else:
            area = self.settings_panel if self.view_app == "settings" else self.browser_box
            focus_native(self.window, native_controls(area), command)

    def on_key(self, _window, event):
        if self.setup is not None:
            return False
        if event.keyval == Gdk.KEY_F1 or (event.keyval == Gdk.KEY_Escape and self.view_app):
            if self.pair_panel.get_visible() and event.keyval == Gdk.KEY_Escape:
                self.hide_pair_panel()
            else:
                self.go_home()
            return True
        if self.view_app == "browser" and event.state & Gdk.ModifierType.CONTROL_MASK:
            if event.keyval == Gdk.KEY_l:
                self.address.grab_focus()
                self.address.select_region(0, -1)
                return True
        return False

    def on_destroy(self, *_):
        if self.remote_input:
            self.remote_input.close()
        self.close_store_player()
        self.close_pairing()
        if Gtk.main_level():
            Gtk.main_quit()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    Tribox()
    Gtk.main()
