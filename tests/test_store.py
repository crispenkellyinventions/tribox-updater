import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
import hashlib
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "package-root/usr/lib/tribox-tv"))

import store
import store_installer


ARCHIVE = b"tribox application fixture"
APP = {
    "id": "pandora", "name": "Pandora", "description": "Play Pandora.", "version": "1.0.1",
    "package": {"sha256": hashlib.sha256(ARCHIVE).hexdigest(), "web_url": "https://www.pandora.com/"},
}


def catalog(*entries):
    return json.dumps({"version": 1, "apps": entries}).encode()


class CatalogTests(unittest.TestCase):
    def test_bundled_entries_have_install_metadata(self):
        bundled = ROOT / "package-root/usr/lib/tribox-tv/catalog.json"
        apps = {entry["id"]: entry for entry in store.parse_catalog(bundled.read_bytes())}
        self.assertNotIn("package", apps["video-jukebox"])
        for app_id in ("pandora", "youtube-music", "youtube"):
            self.assertTrue(apps[app_id]["package"]["icon"])
            self.assertTrue((bundled.parent / "ui/store-icons" / f"{app_id}.png").is_file())

    def test_builtin_artwork_is_installed_and_matches_home_button(self):
        from PIL import Image
        ui = ROOT / "package-root/usr/lib/tribox-tv/ui"
        html = (ui / "index.html").read_text()
        self.assertRegex(html, r'<h1 id="store-title"><img[^>]+src="store-icons/trit-store\.png"[^>]*>Trit Store</h1>')
        for button, icon in (("jukebox", "video-jukebox"),
                             ("browser", "trit-browser"),
                             ("store", "trit-store"),
                             ("settings", "settings")):
            with self.subTest(app=button):
                self.assertRegex(html, r'<button type="button"[^>]+data-app="' + button
                                 + r'">\s*<img[^>]+src="store-icons/' + icon + r'\.png"')
                with Image.open(ui / "store-icons" / (icon + ".png")) as image:
                    self.assertEqual(image.size, (384, 384))
                    self.assertEqual(image.format, "PNG")
                    image.verify()

    def test_rejects_unsafe_package_metadata(self):
        for fields in ({"sha256": "a" * 63}, {"web_url": "http://www.pandora.com/"},
                       {"web_url": "https://person:pass@www.pandora.com/"}, {"icon": "yes"}):
            with self.subTest(fields=fields):
                entry = {**APP, "package": {**APP["package"], **fields}}
                with self.assertRaises(store.CatalogError):
                    store.parse_catalog(catalog(entry))
        with self.assertRaises(store.CatalogError):
            store.parse_catalog(catalog({**APP, "version": "../candidate"}))


class InstallTests(unittest.TestCase):
    def test_verified_download_and_fixed_path(self):
        fields = {"Package": "tribox-pandora", "Version": "1.0.1", "Architecture": "all"}
        with TemporaryDirectory() as directory, \
                patch.object(store_installer, "open_store_file", return_value=io.BytesIO(ARCHIVE)) as source, \
                patch.object(store_installer, "package_metadata", return_value=fields):
            path = store_installer.download_app(APP, Path(directory), "arm64")
            source.assert_called_once_with("downloads/tribox-pandora_1.0.1_all.deb")
            self.assertEqual(path.read_bytes(), ARCHIVE)

    def test_bad_digest_and_wrong_package_are_rejected(self):
        for archive, fields in (
            (b"changed", {"Package": "tribox-pandora", "Version": "1.0.1", "Architecture": "all"}),
            (ARCHIVE, {"Package": "tribox-tv-update", "Version": "1.0.1", "Architecture": "all"}),
        ):
            with self.subTest(archive=archive), TemporaryDirectory() as directory, \
                    patch.object(store_installer, "open_store_file", return_value=io.BytesIO(archive)), \
                    patch.object(store_installer, "package_metadata", return_value=fields):
                with self.assertRaises(store_installer.InstallError):
                    store_installer.download_app(APP, Path(directory), "arm64")

    def test_installs_app_and_missing_chrome_in_one_transaction(self):
        for chrome in (False, True):
            with self.subTest(chrome=chrome), TemporaryDirectory() as tmp:
                directory = Path(tmp)
                before = {"google-chrome-stable": "159"} if chrome else {}
                after = {"google-chrome-stable": "159", "tribox-pandora": "1.0.1"}
                chrome_archive = directory / "chrome.deb"
                app_archive = directory / "pandora.deb"
                with patch.object(store_installer, "STATE", directory), \
                        patch.object(store_installer, "published_app", return_value=APP), \
                        patch.object(store_installer, "installed_versions", side_effect=(before, after)), \
                        patch.object(store_installer, "command", return_value="arm64") as run, \
                        patch.object(store_installer, "download_app", return_value=app_archive), \
                        patch.object(store_installer, "download_chrome", return_value=chrome_archive) as fetch:
                    self.assertEqual(store_installer.install_app("pandora"), "Pandora is ready to open.")
                self.assertEqual(fetch.call_count, 0 if chrome else 1)
                apt = run.call_args.args
                self.assertEqual(apt[0], "/usr/bin/apt-get")
                self.assertIn("--no-remove", apt)
                self.assertEqual(apt[apt.index("install") + 1:],
                                 (str(app_archive),) if chrome else (str(app_archive), str(chrome_archive)))

    def test_chrome_download_scopes_apt_to_the_google_key(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            chrome = directory / "google-chrome-stable_159_arm64.deb"
            chrome.touch()
            with patch.object(store_installer, "command") as update, \
                    patch.object(store_installer.subprocess, "run") as fetch, \
                    patch.object(store_installer, "package_metadata", return_value={
                        "Package": "google-chrome-stable", "Architecture": "arm64"
                    }):
                self.assertEqual(store_installer.download_chrome(directory, "arm64"), chrome)
            self.assertEqual(update.call_args.args[-1], "update")
            self.assertEqual(fetch.call_args.args[0][-2:], ("download", "google-chrome-stable:arm64"))
            self.assertIn(f"signed-by={store_installer.GOOGLE_KEY}",
                          (directory / "chrome.list").read_text())
            self.assertIn("Dir::Etc::sourceparts=-", update.call_args.args)

    def test_invalid_socket_request_does_not_reach_the_installer(self):
        client = Mock()
        client.makefile.return_value = io.BytesIO(b"../../tribox-tv-update\n")
        with patch.object(store_installer, "install_app") as install:
            store_installer.reply_to(client)
        install.assert_not_called()
        self.assertFalse(json.loads(client.sendall.call_args.args[0])["ok"])

    def test_update_opcode_starts_only_the_existing_updater(self):
        client = Mock()
        client.makefile.return_value = io.BytesIO(b"UPDATE\n")
        with patch.object(store_installer, "command") as command, \
                patch.object(store_installer, "install_app") as install:
            store_installer.reply_to(client)
        command.assert_called_once_with("/usr/bin/systemctl", "start", "tribox-update.service")
        install.assert_not_called()
        self.assertTrue(json.loads(client.sendall.call_args.args[0])["ok"])
