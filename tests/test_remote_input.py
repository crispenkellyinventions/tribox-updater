from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "package-root/usr/lib/tribox-tv"))
from remote_input import RemoteInput, valid_control

class Codes:
    def __getattr__(self, name):
        return name

class Device:
    def __init__(self, *args, **kwargs):
        self.events = []
    def write(self, *event):
        self.events.append(event)
    def syn(self):
        pass
    def close(self):
        pass

class RemoteInputTests(unittest.TestCase):
    def test_mouse_cursor_and_click_are_kernel_events(self):
        with patch.dict(sys.modules, {"evdev": SimpleNamespace(UInput=Device, ecodes=Codes())}):
            device = RemoteInput()
            device.handle("pointer", "30,-20")
            device.handle("pointer", "click")
            self.assertIn(("EV_REL", "REL_X", 30), device.mouse.events)
            self.assertIn(("EV_REL", "REL_Y", -20), device.mouse.events)
            self.assertIn(("EV_KEY", "BTN_LEFT", 1), device.mouse.events)
            self.assertIn(("EV_KEY", "BTN_LEFT", 0), device.mouse.events)

    def test_keyboard_text_and_select(self):
        with patch.dict(sys.modules, {"evdev": SimpleNamespace(UInput=Device, ecodes=Codes())}):
            device = RemoteInput()
            device.handle("type", "Hi!")
            device.handle("key", "select")
            for expected in [("EV_KEY", "KEY_LEFTSHIFT", 1), ("EV_KEY", "KEY_H", 1),
                             ("EV_KEY", "KEY_I", 1), ("EV_KEY", "KEY_1", 1),
                             ("EV_KEY", "KEY_ENTER", 1), ("EV_KEY", "KEY_LEFTSHIFT", 0)]:
                self.assertIn(expected, device.keyboard.events)

    def test_rejects_power_or_excessive_input(self):
        self.assertFalse(valid_control("key", "power"))
        self.assertFalse(valid_control("pointer", "121,0"))
        self.assertFalse(valid_control("type", "a\n"))
