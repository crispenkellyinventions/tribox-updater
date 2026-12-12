"""Local owner registration and Wi-Fi setup for the Tribox console."""
import hashlib
import json
import os
import re
import secrets
import time
import uuid
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Thread

from gi.repository import Gio, GLib, Gtk


NM = "org.freedesktop.NetworkManager"
ROOT = "/org/freedesktop/NetworkManager"
VAR = GLib.Variant


def save_owner(path, name, email, pin, network):
    salt = secrets.token_bytes(16)
    record = {
        "name": name, "email": email, "network": network,
        "passcode": {
            "algorithm": "pbkdf2-sha256", "iterations": 600000, "salt": salt.hex(),
            "hash": hashlib.pbkdf2_hmac("sha256", pin.encode("ascii"), salt, 600000).hex(),
        },
    }
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as temporary:
        temporary_path = Path(temporary.name)
        try:
            json.dump(record, temporary)
            temporary.flush()
            os.fsync(temporary.fileno())
            os.replace(temporary_path, path)
        finally:
            temporary_path.unlink(missing_ok=True)


class Wifi:
    def __init__(self):
        self.bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)

    def call(self, path, interface, method, arguments=None):
        return self.bus.call_sync(
            NM, path, interface, method, arguments, None,
            Gio.DBusCallFlags.NONE, 12000, None,
        ).unpack()

    def properties(self, path, interface):
        return self.call(path, "org.freedesktop.DBus.Properties", "GetAll",
                         VAR("(s)", (interface,)))[0]

    def scan(self):
        devices = self.call(ROOT, NM, "GetDevices")[0]
        access_points = {}
        for device in devices:
            properties = self.properties(device, NM + ".Device")
            if properties.get("DeviceType") != 2 or not properties.get("Managed"):
                continue
            wireless = NM + ".Device.Wireless"
            try:
                self.call(device, wireless, "RequestScan", VAR("(a{sv})", ({},)))
            except GLib.Error:
                pass
            for attempt in range(4):
                points = self.call(device, wireless, "GetAccessPoints")[0]
                if points or attempt == 3:
                    break
                time.sleep(1)
            for point in points:
                ap = self.properties(point, NM + ".AccessPoint")
                ssid = bytes(ap["Ssid"])
                flags = ap["WpaFlags"] | ap["RsnFlags"]
                security = ("wpa-psk" if flags & 0x100 else "sae" if flags & 0x400
                            else "unsupported" if flags or ap["Flags"] & 1 else "")
                if not ssid or security == "unsupported":
                    continue
                strength = ap["Strength"]
                key = (ssid, security)
                previous = access_points.get(key)
                if previous is None or strength > previous[0]:
                    access_points[key] = (strength, ssid, security, device, point)
        return sorted(access_points.values(), reverse=True)

    def connect(self, network, password):
        _, ssid, security, device, point = network
        label = ssid.decode("utf-8", errors="replace")
        profile = {
            "connection": {"id": VAR("s", label), "uuid": VAR("s", str(uuid.uuid4())),
                           "type": VAR("s", "802-11-wireless"), "autoconnect": VAR("b", True)},
            "802-11-wireless": {"ssid": VAR("ay", ssid), "mode": VAR("s", "infrastructure")},
            "ipv4": {"method": VAR("s", "auto"), "route-metric": VAR("x", 650)},
            "ipv6": {"method": VAR("s", "auto"), "route-metric": VAR("x", 650)},
        }
        if security:
            profile["802-11-wireless-security"] = {
                "key-mgmt": VAR("s", security), "psk": VAR("s", password),
            }
        settings, active, _ = self.call(
            ROOT, NM, "AddAndActivateConnection2",
            VAR("(a{sa{sv}}ooa{sv})", (profile, device, point, {"persist": VAR("s", "memory")})),
        )
        saved = False
        try:
            for _ in range(35):
                state = self.properties(active, NM + ".Connection.Active")["State"]
                if state == 2:
                    self.call(settings, NM + ".Settings.Connection", "Save")
                    saved = True
                    return
                if state >= 3:
                    break
                time.sleep(1)
            raise RuntimeError("Wi-Fi could not connect.")
        finally:
            if not saved:
                try:
                    self.call(settings, NM + ".Settings.Connection", "Delete")
                except GLib.Error:
                    pass


class OnScreenKeyboard(Gtk.Box):
    def __init__(self, *entries):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.entries = entries
        self.active_entry = entries[0]
        for entry in entries:
            entry.connect("focus-in-event", self.remember_entry)
        self.keys = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.keys.set_no_show_all(True)
        keyboard = Gtk.ToggleButton(label="On-screen keyboard")
        keyboard.set_focus_on_click(False)
        keyboard.connect("toggled", lambda button: self.keys.set_visible(button.get_active()))
        self.pack_start(keyboard, False, False, 0)
        self.pack_start(self.keys, False, False, 0)
        self.shift = False
        self.draw_keys()

    def remember_entry(self, entry, _event):
        self.active_entry = entry
        return False

    def draw_keys(self):
        for child in self.keys.get_children():
            child.destroy()
        rows = ("1234567890", "qwertyuiop", "asdfghjkl", "zxcvbnm@._-") if not self.shift else (
            "!#$%^&*()=", "QWERTYUIOP", "ASDFGHJKL", "ZXCVBNM+:/?",
            r'~`[]{}\|;,', """'\"<>_""",
        )
        controls = ("Shift", "Space", "Delete", "Next") if len(self.entries) > 1 else ("Shift", "Space", "Delete")
        for labels in (*rows, controls):
            row = Gtk.Box(spacing=2, halign=Gtk.Align.CENTER)
            for label in labels:
                button = Gtk.Button(label=label)
                button.set_focus_on_click(False)
                button.connect("clicked", self.key, label)
                row.pack_start(button, False, False, 0)
            self.keys.pack_start(row, False, False, 0)
            row.show_all()

    def key(self, _button, label):
        entry = self.active_entry
        if label == "Shift":
            self.shift = not self.shift
            self.draw_keys()
        elif label == "Next":
            entries = [item for item in self.entries if item.get_sensitive()]
            entries[(entries.index(entry) + 1) % len(entries)].grab_focus()
        elif entry.get_sensitive():
            selection = entry.get_selection_bounds()
            start, end = selection if selection else (entry.get_position(),) * 2
            if label == "Delete":
                entry.delete_text(max(0, start - (start == end)), end)
            else:
                entry.delete_text(start, end)
                entry.set_position(entry.insert_text(" " if label == "Space" else label, start))


class FirstRun(Gtk.Box):
    def __init__(self, path, finish):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.path, self.finish = path, finish
        self.networks = []
        self.get_style_context().add_class("first-run")
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.pack_start(scroller, True, True, 0)
        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        panel.set_halign(Gtk.Align.CENTER)
        panel.set_valign(Gtk.Align.CENTER)
        panel.set_border_width(18)
        scroller.add(panel)
        heading = Gtk.Label(label="Let’s get started", xalign=0)
        heading.get_style_context().add_class("setup-title")
        panel.pack_start(heading, False, False, 0)
        self.form = panel
        self.name = self.entry("Full name", 100)
        self.email = self.entry("Email", 254)
        self.pin = self.entry("Four-digit passcode", 4, secret=True)
        self.pin.set_input_purpose(Gtk.InputPurpose.PIN)

        self.select = Gtk.ComboBoxText()
        self.select.append_text("Continue without Wi-Fi")
        self.select.set_active(0)
        self.select.connect("changed", self.network_changed)
        panel.pack_start(self.select, False, False, 0)
        self.password = self.entry("Wi-Fi password", 64, secret=True)
        self.password.set_sensitive(False)
        actions = Gtk.Box(spacing=8)
        panel.pack_start(actions, False, False, 0)
        self.scan_button = Gtk.Button(label="Scan Wi-Fi")
        self.scan_button.connect("clicked", self.scan)
        actions.pack_start(self.scan_button, True, True, 0)
        self.save_button = Gtk.Button(label="Finish setup")
        self.save_button.connect("clicked", self.save)
        actions.pack_start(self.save_button, True, True, 0)
        self.status = Gtk.Label(xalign=0)
        self.status.set_line_wrap(True)
        self.status.set_max_width_chars(45)
        panel.pack_start(self.status, False, False, 0)
        panel.pack_start(OnScreenKeyboard(self.name, self.email, self.pin, self.password), False, False, 0)
        GLib.idle_add(self.scan)

    def entry(self, label, length, secret=False):
        entry = Gtk.Entry(max_length=length, visibility=not secret, width_chars=28)
        entry.set_placeholder_text(label)
        entry.get_accessible().set_name(label)
        self.form.pack_start(entry, False, False, 0)
        return entry

    def network_changed(self, _select):
        index = self.select.get_active()
        self.password.set_text("")
        self.password.set_sensitive(index > 0 and bool(self.networks[index - 1][2]))

    def scan(self, *_):
        self.scan_button.set_sensitive(False)
        self.status.set_text("Looking for Wi-Fi networks…")
        Thread(target=self.scan_worker, daemon=True).start()
        return GLib.SOURCE_REMOVE

    def scan_worker(self):
        try:
            networks = Wifi().scan()
        except (GLib.Error, ValueError):
            networks = []
        GLib.idle_add(self.show_networks, networks)

    def show_networks(self, networks):
        self.networks = networks
        self.select.remove_all()
        self.select.append_text("Continue without Wi-Fi")
        for _, ssid, security, _, _ in networks:
            self.select.append_text(ssid.decode("utf-8", errors="replace") + (" (secured)" if security else ""))
        self.select.set_active(0)
        self.scan_button.set_sensitive(True)
        self.status.set_text("" if networks else "No supported Wi-Fi networks found. You can continue with Ethernet.")

    def save(self, _button):
        name, email, pin = (entry.get_text().strip() for entry in (self.name, self.email, self.pin))
        if not name or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
            self.status.set_text("Enter your name and a valid email address.")
            return
        if not re.fullmatch(r"[0-9]{4}", pin):
            self.status.set_text("Enter a four-digit passcode.")
            return
        index = self.select.get_active()
        network = self.networks[index - 1] if index > 0 else None
        password = self.password.get_text()
        if network and network[2] and not (8 <= len(password) <= 63 or re.fullmatch("[0-9a-fA-F]{64}", password)):
            self.status.set_text("Enter the Wi-Fi password or choose to continue without Wi-Fi.")
            return
        self.form.set_sensitive(False)
        self.status.set_text("Connecting to Wi-Fi…" if network else "Saving your profile…")
        Thread(target=self.save_worker, args=(name, email, pin, network, password), daemon=True).start()

    def save_worker(self, name, email, pin, network, password):
        if network:
            try:
                Wifi().connect(network, password)
            except (GLib.Error, RuntimeError, ValueError, KeyError):
                GLib.idle_add(self.retry, "Could not connect to Wi-Fi. Check the password, or continue with Ethernet.")
                return
        try:
            selected = network[1].decode("utf-8", errors="replace") if network else None
            save_owner(self.path, name, email, pin, selected)
        except OSError:
            GLib.idle_add(self.retry, "Could not save setup. Please try again.")
            return
        GLib.idle_add(self.finish)

    def retry(self, message):
        self.form.set_sensitive(True)
        self.status.set_text(message)
