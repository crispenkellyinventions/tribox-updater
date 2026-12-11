#!/usr/bin/python3
"""The fullscreen Tribox window and its separate web browsing view."""

from configparser import ConfigParser
from io import BytesIO
import json
import logging
import os
from pathlib import Path
from threading import Thread
import sys
from urllib.parse import quote_plus, urlsplit

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("WebKit2", "4.1")
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk, WebKit2
import qrcode

from phone import PhonePairing
from store import CatalogError, fetch_catalog, parse_catalog

ROOT = Path(__file__).resolve().parent
HOME_PAGE = (ROOT / "ui" / "index.html").as_uri()
DATA = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "tribox-tv"
CACHE = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "tribox-tv"
SETTINGS = Path(os.environ.get("TRIBOX_CONFIG", "/etc/tribox-tv/launcher.ini"))
BUILD_VERSION = ROOT / "version.txt"
READY_VERSION = Path("/var/lib/tribox-updater/ready-version")


def is_web_url(address):
    if not isinstance(address, str) or len(address) > 2048:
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
        if path.stat().st_size > 150_000:
            return []
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return [address for address in data[:40] if is_web_url(address)]
    except (OSError, ValueError):
        pass
    return []


def entry_button(label, callback):
    button = Gtk.Button(label=label)
    button.connect("clicked", callback)
    return button


class Tribox:
    def __init__(self):
        self.settings = ConfigParser(interpolation=None)
        self.settings.read(SETTINGS)
        self.idle_seconds = min(3600, max(5, self.settings.getint("launcher", "idle_seconds", fallback=45)))
        self.jukebox_url = self.settings.get("launcher", "jukebox_url", fallback="")
        self.phone_enabled = self.settings.getboolean("browser", "phone_pairing", fallback=True)
        self.phone_ip = self.settings.get("browser", "phone_ip", fallback="")
        self.store_repo = self.settings.get("store", "repository", fallback="crispenkellyinventions/tribox-apps")
        self.store_path = self.settings.get("store", "catalog_path", fallback="catalog.json")
        self.store_busy = False
        self.catalog = parse_catalog((ROOT / "catalog.json").read_bytes())
        self.pairing = None
        self.pair_expiry = 0
        self.view_app = None
        self.queue_path = DATA / "queue.json"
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
        self.window.show_all()
        self.flash.hide()
        self.pair_panel.hide()
        if not self.phone_enabled:
            self.phone_button.hide()
        if "--windowed" not in sys.argv:
            self.window.fullscreen()
        self.ui.load_uri(HOME_PAGE)
        self.running_version = BUILD_VERSION.read_text(encoding="ascii").strip()
        if os.environ.get("TRIBOX_RELAUNCH_ON_UPDATE") == "yes":
            GLib.timeout_add_seconds(10, self.check_for_installed_update)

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
        self.phone_button = entry_button("Type with phone", self.toggle_pairing)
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
        self.pair_panel.pack_end(entry_button("Close", lambda *_: self.close_pairing()), False, False, 0)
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
        if action == "ready":
            settings = {"idleSeconds": self.idle_seconds, "queue": self.queue, "catalog": self.catalog}
            self.ui_script("window.tribox.initialize(" + json.dumps(settings, ensure_ascii=True) + ")")
        elif action == "open" and data == "browser":
            self.open_browser("browser")
        elif action == "open" and data == "jukebox":
            if is_web_url(self.jukebox_url):
                self.open_browser("jukebox")
            else:
                self.ui_script("window.tribox.showJukebox()")
        elif action == "open" and data == "store":
            self.ui_script("window.tribox.showStore()")
            self.refresh_store()
        elif action == "reload-after-update":
            if (os.environ.get("TRIBOX_RELAUNCH_ON_UPDATE") == "yes"
                    and self.view_app is None and self.update_is_ready()):
                self.window.destroy()
        elif action == "store-refresh":
            self.refresh_store()
        elif action == "queue" and isinstance(data, list) and len(data) <= 40:
            if all(is_web_url(address) for address in data):
                self.save_queue(data)

    def update_is_ready(self):
        try:
            ready = READY_VERSION.read_text(encoding="ascii").strip()
            return bool(ready and ready != self.running_version
                        and ready == BUILD_VERSION.read_text(encoding="ascii").strip())
        except (OSError, UnicodeError):
            return False

    def check_for_installed_update(self):
        if self.view_app is None and self.update_is_ready():
            self.ui_script("window.tribox?.reloadIfIdle()")
        return GLib.SOURCE_CONTINUE

    def refresh_store(self):
        if self.store_busy:
            return
        if not self.store_repo:
            self.show_store_update(None, "Showing the catalog included with this update.")
            return
        self.store_busy = True
        self.ui_script('window.tribox.updateStore(null, "Checking the repository…", true)')
        Thread(target=self.load_store, name="trit-store", daemon=True).start()

    def load_store(self):
        try:
            entries = fetch_catalog(self.store_repo, self.store_path)
            GLib.idle_add(self.show_store_update, entries, "Catalog updated from GitHub.")
        except CatalogError as error:
            GLib.idle_add(self.show_store_update, None, str(error) + " Showing the last available catalog.")

    def show_store_update(self, entries, message):
        self.store_busy = False
        self.ui_script(
            "window.tribox.updateStore(" + json.dumps(entries, ensure_ascii=True)
            + ", " + json.dumps(message, ensure_ascii=True) + ", false)"
        )
        return GLib.SOURCE_REMOVE

    def save_queue(self, queue):
        self.queue = queue
        try:
            DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
            tmp = self.queue_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(queue), encoding="utf-8")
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
        self.close_pairing()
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

    def toggle_pairing(self, *_):
        if self.pairing:
            self.close_pairing()
            return
        try:
            self.pairing = PhonePairing(self.phone_event, self.phone_ip, ROOT / "ui" / "phone.html")
            code = qrcode.QRCode(box_size=5, border=3)
            code.add_data(self.pairing.url)
            pixels = BytesIO()
            code.make_image(fill_color="black", back_color="white").save(pixels, format="PNG")
            image = GdkPixbuf.PixbufLoader.new_with_type("png")
            image.write(pixels.getvalue())
            image.close()
            self.pair_image.set_from_pixbuf(image.get_pixbuf())
        except (OSError, ValueError, GLib.Error):
            self.close_pairing()
            self.notice("Connect Tribox and your phone to the same network, then try again.")
            return
        self.pair_instructions.set_text(
            "Scan with your phone while it’s on the same network. "
            "You can type an address or search and open it on the TV."
        )
        self.pair_panel.show_all()
        self.pair_panel.show()
        self.pair_expiry = GLib.timeout_add_seconds(600, self.expire_pairing)

    def expire_pairing(self):
        self.pair_expiry = 0
        self.close_pairing()
        return GLib.SOURCE_REMOVE

    def close_pairing(self):
        if self.pair_expiry:
            GLib.source_remove(self.pair_expiry)
            self.pair_expiry = 0
        if self.pairing:
            self.pairing.close()
            self.pairing = None
        self.pair_panel.hide()

    def phone_event(self, token, action, value):
        GLib.idle_add(self.apply_phone_event, token, action, value)

    def apply_phone_event(self, token, action, value):
        if self.pairing and token == self.pairing.token and self.view_app == "browser":
            self.address.set_text(value)
            if action == "open":
                self.on_address(self.address)
        return GLib.SOURCE_REMOVE

    def on_key(self, _window, event):
        if event.keyval == Gdk.KEY_F1 or (event.keyval == Gdk.KEY_Escape and self.view_app):
            if self.pairing and event.keyval == Gdk.KEY_Escape:
                self.close_pairing()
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
        self.close_pairing()
        if Gtk.main_level():
            Gtk.main_quit()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    Tribox()
    Gtk.main()
