import http.client
import json
from pathlib import Path
import sys
import unittest


LAUNCHER = Path(__file__).resolve().parents[1] / "package-root/usr/lib/tribox-tv"
sys.path.insert(0, str(LAUNCHER))
from phone import PhonePairing


class PhoneNavigationTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.pairing = PhonePairing(
            lambda _, action, value: self.events.append((action, value)),
            "127.0.0.1",
            LAUNCHER / "ui",
        )
        self.addCleanup(self.pairing.close)
        self.host = self.pairing.server.expected_host

    def send(self, action, value, authorized=True, same_origin=True):
        connection = http.client.HTTPConnection(self.host, timeout=2)
        try:
            connection.request("POST", "/control", json.dumps({"action": action, "value": value}), {
                "Origin": "http://" + (self.host if same_origin else "example.com"),
                "X-Tribox-Token": self.pairing.token if authorized else "",
                "Content-Type": "application/json",
            })
            with connection.getresponse() as response:
                return response.status
        finally:
            connection.close()

    def test_directional_pad_and_back(self):
        directions = ("left", "right", "up", "down", "select", "back")
        for direction in directions:
            with self.subTest(direction=direction):
                self.assertEqual(self.send("navigate", direction), 204)
        self.assertEqual(self.events, [("navigate", direction) for direction in directions])

    def test_rejects_unrecognized_or_unpaired_navigation(self):
        self.assertEqual(self.send("navigate", "Enter"), 400)
        self.assertEqual(self.send("navigate", "select", authorized=False), 403)
        self.assertEqual(self.send("navigate", "select", same_origin=False), 403)
        self.assertEqual(self.events, [])

    def test_search_and_clear_store_search(self):
        self.assertEqual(self.send("store-search", "Video"), 204)
        self.assertEqual(self.send("store-search", ""), 204)
        self.assertEqual(self.send("store-search", "x" * 161), 400)
        self.assertEqual(self.events, [("store-search", "Video"), ("store-search", "")])


if __name__ == "__main__":
    unittest.main()
