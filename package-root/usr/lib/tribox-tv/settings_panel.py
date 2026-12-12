"""Local network, power, and update controls for the Tribox console."""

import logging
import re
import subprocess
from pathlib import Path
from threading import Thread

from gi.repository import Gio, GLib, Gtk

from first_run import NM, ROOT, VAR, OnScreenKeyboard, Wifi
from phone import lan_ip


VERSION = Path(__file__).with_name("version.txt")
UPDATE_UNIT = "tribox-update.service"
LOGIN = "org.freedesktop.login1"


class SettingsPanel(Gtk.Box):
    def __init__(self, home, network_changed, running_version):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.network_changed = network_changed
        self.networks = []
        self.wifi_enabled = None
        self.busy = False
        self.dialog = None
        self.get_style_context().add_class("first-run")
        self.get_style_context().add_class("settings-panel")

        header = Gtk.Box(spacing=12)
        header.get_style_context().add_class("topbar")
        self.pack_start(header, False, False, 0)
        self.home = self.button(header, "‹ Home", home)
        self.heading(header, "Settings")

        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.pack_start(scroller, True, True, 0)
        self.form = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.form.set_border_width(22)
        scroller.add(self.form)

        self.heading(self.form, "Network")
        self.connection = self.label("")
        network_actions = Gtk.Box(spacing=8)
        self.form.pack_start(network_actions, False, False, 0)
        self.radio = self.button(network_actions, "Enable Wi-Fi", self.toggle_wifi)
        self.scan = self.button(network_actions, "Scan Wi-Fi", self.refresh)

        self.select = Gtk.ComboBoxText()
        self.select.connect("changed", self.select_network)
        self.form.pack_start(self.select, False, False, 0)
        self.select.connect("focus-out-event", lambda *_: self.finish_network_choice())
        self.network_hint = self.label("Use ↑ or ↓ to choose a network, then press OK.")
        self.network_hint.set_no_show_all(True)
        self.password = Gtk.Entry(visibility=False, max_length=64)
        self.password.set_placeholder_text("Wi-Fi password")
        self.password.get_accessible().set_name("Wi-Fi password")
        self.password.connect("activate", self.connect_wifi)
        self.form.pack_start(self.password, False, False, 0)
        self.connect_button = self.button(self.form, "Connect", self.connect_wifi)
        self.keyboard = OnScreenKeyboard(self.password)
        self.password.set_no_show_all(True)
        self.keyboard.show_all()
        self.keyboard.set_no_show_all(True)
        self.form.pack_start(self.keyboard, False, False, 0)
        self.network_status = self.label("")
        self.select_network()

        self.heading(self.form, "System")
        self.update_status = self.label(f"Tribox {running_version}")
        self.button(self.form, "Check and install updates", self.update)
        power = Gtk.Box(spacing=8)
        self.form.pack_start(power, False, False, 0)
        self.button(power, "Reboot", lambda *_: self.power("Reboot", "Reboot Tribox?"))
        self.button(power, "Shut down", lambda *_: self.power("PowerOff", "Shut down Tribox?"))
        self.power_status = self.label("")

    @staticmethod
    def button(parent, label, callback):
        button = Gtk.Button(label=label)
        button.connect("clicked", callback)
        parent.pack_start(button, False, False, 0)
        return button

    @staticmethod
    def heading(parent, text):
        label = Gtk.Label(label=text, xalign=0)
        label.get_style_context().add_class("setup-title")
        parent.pack_start(label, False, False, 0)

    def label(self, text):
        label = Gtk.Label(label=text, xalign=0, wrap=True)
        self.form.pack_start(label, False, False, 0)
        return label

    def open(self):
        self.home.grab_focus()
        if not self.busy:
            self.refresh()

    def run(self, status, message, work, success, failure):
        if self.busy:
            return
        self.busy = True
        self.form.set_sensitive(False)
        status.set_text(message)

        def worker():
            try:
                result = work()
            except (GLib.Error, OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as error:
                logging.warning("Tribox Settings operation failed (%s)", type(error).__name__)
                GLib.idle_add(finished, lambda: status.set_text(failure))
            else:
                GLib.idle_add(finished, lambda: success(result))

        def finished(callback):
            self.busy = False
            self.form.set_sensitive(True)
            callback()
            return GLib.SOURCE_REMOVE

        Thread(target=worker, daemon=True).start()

    def refresh(self, *_):
        self.run(self.network_status, "Looking for Wi-Fi networks…", self.read_network,
                 self.show_network, "Could not read network settings.")

    def read_network(self, wifi=None):
        try:
            address = lan_ip("")
        except OSError:
            address = None
        try:
            wifi = wifi or Wifi()
            properties = wifi.properties(ROOT, NM)
            enabled = properties["WirelessEnabled"]
            available = properties["WirelessHardwareEnabled"]
            active = []
            for path in properties["ActiveConnections"]:
                connection = wifi.properties(path, NM + ".Connection.Active")
                if connection["State"] == 2 and connection["Type"] == "802-11-wireless":
                    active.append(connection["Id"])
            networks = wifi.scan() if enabled and available else []
        except GLib.Error:
            return address, None, False, [], []
        return address, enabled, available, active, networks

    def show_network(self, result):
        address, self.wifi_enabled, available, active, self.networks = result
        ip = f"Local IP   {address}" if address else "No local IP address"
        self.connection.set_text(ip + ("   •   Wi-Fi   " + ", ".join(active) if active else ""))
        self.radio.set_label("Disable Wi-Fi" if self.wifi_enabled else "Enable Wi-Fi")
        self.radio.set_sensitive(available)
        self.scan.set_sensitive(available and bool(self.wifi_enabled))
        self.finish_network_choice()
        self.select.remove_all()
        self.select.append_text("Choose a Wi-Fi network")
        for strength, ssid, security, _, _ in self.networks:
            name = ssid.decode("utf-8", errors="replace")
            lock = " · Secured" if security else ""
            self.select.append_text(f"{name} · {strength}%{lock}")
        self.select.set_active(0)
        self.select.set_sensitive(bool(self.networks))
        if self.wifi_enabled is None:
            message = "NetworkManager is unavailable. Ethernet settings are managed by Ubuntu."
        elif not available:
            message = "Wi-Fi is unavailable. Check the adapter and hardware switch."
        elif not self.wifi_enabled:
            message = "Wi-Fi is off."
        elif not self.networks:
            message = "No supported Wi-Fi networks found."
        else:
            message = ""
        self.network_status.set_text(message)
        self.network_changed()

    def select_network(self, *_):
        index = self.select.get_active()
        self.password.set_text("")
        secured = index > 0 and bool(self.networks[index - 1][2])
        self.password.set_visible(secured)
        self.keyboard.set_visible(secured)
        self.connect_button.set_sensitive(index > 0)

    def finish_network_choice(self):
        self.network_hint.hide()
        self.select.get_style_context().remove_class("remote-adjusting")
        return False

    def navigate_network(self, command):
        focus = self.get_toplevel().get_focus()
        if not self.select.is_sensitive() or focus is None or not (
            focus == self.select or focus.is_ancestor(self.select)
        ):
            return False
        if command == "select":
            if self.network_hint.get_visible():
                self.finish_network_choice()
            else:
                self.select.get_style_context().add_class("remote-adjusting")
                self.network_hint.show()
            return True
        if not self.network_hint.get_visible():
            return False
        if command == "back":
            self.finish_network_choice()
        elif command in ("up", "down"):
            step = -1 if command == "up" else 1
            self.select.set_active(max(0, min(len(self.networks), self.select.get_active() + step)))
        else:
            return False
        return True

    def toggle_wifi(self, *_):
        enabled = not self.wifi_enabled

        def change():
            wifi = Wifi()
            wifi.call(ROOT, "org.freedesktop.DBus.Properties", "Set",
                      VAR("(ssv)", (NM, "WirelessEnabled", VAR("b", enabled))))
            return self.read_network(wifi)

        self.run(self.network_status, "Changing Wi-Fi…", change, self.show_network,
                 "Could not change Wi-Fi. Check the adapter and try again.")

    def connect_wifi(self, *_):
        index = self.select.get_active()
        if index <= 0:
            return
        network = self.networks[index - 1]
        password = self.password.get_text()
        if network[2] and not (8 <= len(password) <= 63 or re.fullmatch("[0-9a-fA-F]{64}", password)):
            self.network_status.set_text("Enter the Wi-Fi password.")
            return
        self.password.set_text("")

        def connect():
            wifi = Wifi()
            wifi.connect(network, password)
            return self.read_network(wifi)

        self.run(self.network_status, "Connecting to Wi-Fi…", connect, self.show_network,
                 "Could not connect to Wi-Fi. Check the password and try again.")

    def update(self, *_):
        def install():
            before = VERSION.read_text(encoding="ascii").strip()
            subprocess.run(["/usr/bin/systemctl", "start", UPDATE_UNIT], check=True)
            after = VERSION.read_text(encoding="ascii").strip()
            if after != before:
                return f"Tribox {after} installed. Return Home to reload the launcher."
            return f"Tribox {after}. No update was installed."

        self.run(self.update_status, "Checking GitHub for updates…", install,
                 self.update_status.set_text, "The update could not finish. Check your connection and try again.")

    def power(self, method, question):
        dialog = Gtk.MessageDialog(transient_for=self.get_toplevel(), modal=True,
                                   message_type=Gtk.MessageType.QUESTION, text=question)
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
        dialog.add_button("Reboot" if method == "Reboot" else "Shut down", Gtk.ResponseType.OK)
        dialog.set_default_response(Gtk.ResponseType.CANCEL)
        self.dialog = dialog
        dialog.get_widget_for_response(Gtk.ResponseType.CANCEL).grab_focus()
        try:
            response = dialog.run()
        finally:
            self.dialog = None
            dialog.destroy()
        if response != Gtk.ResponseType.OK:
            return

        def request():
            bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
            bus.call_sync(LOGIN, "/org/freedesktop/login1", LOGIN + ".Manager", method,
                          VAR("(b)", (False,)), None, Gio.DBusCallFlags.NONE, 12000, None)

        self.run(self.power_status, "Sending power request…", request,
                 lambda _: self.power_status.set_text("Power request accepted."),
                 "Tribox could not complete the power request.")
