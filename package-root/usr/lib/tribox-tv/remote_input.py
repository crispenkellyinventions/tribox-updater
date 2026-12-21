"""Restricted virtual mouse and keyboard for an authenticated Tribox remote."""
import re

KEYS = ("up", "down", "left", "right", "select", "tab", "backspace", "escape",
        "play-pause", "rewind", "fast-forward", "back")
POINTER = ("click", "scroll-up", "scroll-down")
PLAIN = "abcdefghijklmnopqrstuvwxyz0123456789"
PUNCTUATION = {
    " ": ("SPACE", False), "-": ("MINUS", False), "=": ("EQUAL", False),
    "[": ("LEFTBRACE", False), "]": ("RIGHTBRACE", False), "\\": ("BACKSLASH", False),
    ";": ("SEMICOLON", False), "'": ("APOSTROPHE", False), "`": ("GRAVE", False),
    ",": ("COMMA", False), ".": ("DOT", False), "/": ("SLASH", False),
}
for plain, shifted in zip("1234567890-=[]\\;'`,./", "!@#$%^&*()_+{}|:\"~<>?"):
    key = PUNCTUATION.get(plain, (plain, False))[0]
    PUNCTUATION[shifted] = (key, True)


def valid_control(action, value):
    if action == "pointer":
        if value in POINTER:
            return True
        if not re.fullmatch(r"-?[0-9]{1,3},-?[0-9]{1,3}", value):
            return False
        return all(abs(int(part)) <= 120 for part in value.split(","))
    if action == "key":
        return value in KEYS
    if action == "type":
        return 0 < len(value) <= 512 and all(32 <= ord(c) <= 126 for c in value)
    return False


class RemoteInput:
    def __init__(self):
        from evdev import UInput, ecodes as e
        self.e = e
        names = set(PLAIN.upper()) | {key for key, _ in PUNCTUATION.values()} | {
            "LEFTSHIFT", "LEFT", "RIGHT", "UP", "DOWN", "ENTER", "TAB", "BACKSPACE",
            "ESC", "PLAYPAUSE", "BACK", "REWIND", "FASTFORWARD",
        }
        self.keyboard = UInput({e.EV_KEY: [getattr(e, "KEY_" + n) for n in sorted(names)]},
                               name="Tribox Remote Keyboard", phys="tribox/keyboard")
        try:
            self.mouse = UInput({e.EV_KEY: [e.BTN_LEFT, e.BTN_RIGHT],
                                 e.EV_REL: [e.REL_X, e.REL_Y, e.REL_WHEEL]},
                                name="Tribox Remote Pointer", phys="tribox/pointer")
        except Exception:
            self.keyboard.close()
            raise

    def press(self, device, key):
        device.write(self.e.EV_KEY, key, 1)
        device.syn()
        device.write(self.e.EV_KEY, key, 0)
        device.syn()

    def key(self, value):
        names = {"up": "UP", "down": "DOWN", "left": "LEFT", "right": "RIGHT",
                 "select": "ENTER", "tab": "TAB", "backspace": "BACKSPACE", "escape": "ESC",
                 "play-pause": "PLAYPAUSE", "rewind": "LEFT", "fast-forward": "RIGHT",
                 "back": "BACK"}
        self.press(self.keyboard, getattr(self.e, "KEY_" + names[value]))

    def pointer(self, value):
        e, m = self.e, self.mouse
        if value == "click":
            self.press(m, e.BTN_LEFT)
        elif value in ("scroll-up", "scroll-down"):
            m.write(e.EV_REL, e.REL_WHEEL, 1 if value == "scroll-up" else -1)
            m.syn()
        else:
            x, y = map(int, value.split(","))
            m.write(e.EV_REL, e.REL_X, x)
            m.write(e.EV_REL, e.REL_Y, y)
            m.syn()

    def type(self, value):
        e, k = self.e, self.keyboard
        for char in value:
            key, shift = PUNCTUATION.get(char, (char.upper(), char.isupper()))
            if shift:
                k.write(e.EV_KEY, e.KEY_LEFTSHIFT, 1)
                k.syn()
            try:
                self.press(k, getattr(e, "KEY_" + key))
            finally:
                if shift:
                    k.write(e.EV_KEY, e.KEY_LEFTSHIFT, 0)
                    k.syn()

    def handle(self, action, value):
        if valid_control(action, value):
            getattr(self, action)(value)

    def close(self):
        self.keyboard.close()
        self.mouse.close()
