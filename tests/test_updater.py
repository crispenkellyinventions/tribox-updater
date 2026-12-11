import hashlib
from http.client import HTTPMessage
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch
from urllib.request import Request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "package-root/usr/lib/tribox-tv"))
import updater

VERSION = "0.4.1"
PLATFORM = subprocess.check_output(["dpkg", "--print-architecture"], text=True).strip()
ALTERNATE_PLATFORM = "arm64" if PLATFORM != "arm64" else "amd64"
PKG_NAME = f"Tribox_TV_Update_{VERSION}.deb"


class UpdateTests(TestCase):
    @classmethod
    def setUpClass(cls):
        temp = TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        folder = Path(temp.name)
        control = folder / "package/DEBIAN/control"
        control.parent.mkdir(parents=True)
        control.write_text(
            f"Package: tribox-tv-update\nVersion: {VERSION}\nArchitecture: all\n"
            "Maintainer: Tribox\nDescription: Package fixture for the Tribox updater\n",
            encoding="ascii",
        )
        cls.package = folder / PKG_NAME
        subprocess.run(["dpkg-deb", "--root-owner-group", "--build",
                        str(control.parent.parent), str(cls.package)], check=True,
                       stdout=subprocess.DEVNULL)
        cls.payload = cls.package.read_bytes()

    def setUp(self):
        self.release = {
            "tag_name": f"v{VERSION}", "draft": False, "prerelease": False,
            "assets": [{"name": PKG_NAME, "id": 55, "size": len(self.payload),
                        "state": "uploaded",
                        "digest": "sha256:" + hashlib.sha256(self.payload).hexdigest()}],
        }
        self.current = updater.Installed("install", "installed", "0.4.0")
        temp = TemporaryDirectory()
        self.state = Path(temp.name)
        self.addCleanup(temp.cleanup)
        for variable, value in [("STATE", self.state), ("TOKEN", self.state / "token"),
                                ("CONFIG", self.state / "updater.ini")]:
            patcher = patch.object(updater, variable, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        updater.CONFIG.write_text("[updates]\nrepository = owner/tribox-updater\n", encoding="ascii")

    def fake_github(self, suffix, _accept):
        if suffix == "/latest":
            return BytesIO(json.dumps(self.release).encode())
        self.assertEqual(suffix, "/assets/55")
        return BytesIO(self.payload)

    def test_new_version_reaches_apt_with_verified_package(self):
        def run_apt(*args, **kwargs):
            path = Path(args[-1])
            self.assertEqual(path.read_bytes(), self.payload)
            self.assertEqual(path.name, PKG_NAME)
            self.assertIn("--no-remove", args)
            self.assertIn("--only-upgrade", args)
            self.assertEqual((self.state / "pending-version").read_text().strip(), VERSION)

        upgraded = updater.Installed("install", "installed", VERSION)
        original_command = updater.command

        def commands(*args, **kwargs):
            if args[0] == "/usr/bin/apt-get":
                return run_apt(*args, **kwargs)
            return original_command(*args, **kwargs)

        with patch.object(updater.GitHub, "open", side_effect=self.fake_github) as requests, \
             patch.object(updater, "installed", side_effect=[self.current, self.current, upgraded]), \
             patch.object(updater, "command", side_effect=commands):
            updater.update()
        self.assertEqual([call.args[0] for call in requests.call_args_list], ["/latest", "/assets/55"])
        self.assertEqual((self.state / "ready-version").read_text().strip(), VERSION)
        self.assertFalse((self.state / "pending-version").exists())
        self.assertFalse(list(self.state.glob("download-*")))

    def test_no_download_for_equal_version_or_check_only(self):
        for check_only, current_version in [(True, "0.4.0"), (False, VERSION), (False, "0.5.0")]:
            with self.subTest(current=current_version, check_only=check_only), \
                 patch.object(updater.GitHub, "open", side_effect=self.fake_github) as requests, \
                 patch.object(updater, "installed", return_value=updater.Installed("install", "installed", current_version)), \
                 patch.object(updater, "apply_package") as apply:
                updater.update(check_only)
                requests.assert_called_once_with("/latest", "application/vnd.github+json")
                apply.assert_not_called()
        self.assertTrue(updater.is_newer("0.4.10", "0.4.9"))

    def test_hold_avoids_contacting_github(self):
        with patch.object(updater, "installed", return_value=updater.Installed("hold", "installed", "0.4.0")), \
             patch.object(updater.GitHub, "open") as requests:
            updater.update()
            requests.assert_not_called()

    def test_digest_mismatch_is_rejected(self):
        self.release["assets"][0]["digest"] = "sha256:" + "0" * 64
        with patch.object(updater, "installed", return_value=self.current), \
             patch.object(updater.GitHub, "open", side_effect=self.fake_github), \
             patch.object(updater, "apply_package") as apply:
            with self.assertRaisesRegex(updater.UpdateError, "SHA-256 verification"):
                updater.update()
            apply.assert_not_called()
        self.assertFalse(list(self.state.glob("download-*")))

    def test_wrong_package_version_is_rejected(self):
        with self.assertRaisesRegex(updater.UpdateError, "does not match"):
            updater.verify_package(self.package, "0.4.2", PLATFORM)

    def test_draft_prerelease_or_unversioned_release_is_rejected(self):
        for change in [{"draft": True}, {"prerelease": True}, {"tag_name": "latest"},
                       {"tag_name": "v0.4.1-rc1"}]:
            with self.subTest(change=change), \
                 patch.object(updater.GitHub, "open", return_value=BytesIO(
                     json.dumps({**self.release, **change}).encode())):
                with self.assertRaises(updater.UpdateError):
                    updater.GitHub("owner/tribox-updater", None).latest()

    def test_wrong_architecture_and_missing_digest_are_rejected(self):
        del self.release["assets"][0]["digest"]
        with self.assertRaises(updater.UpdateError):
            updater.release_asset(self.release, VERSION, PLATFORM)
        self.release["assets"][0]["name"] = f"Tribox_TV_Update_{VERSION}_{ALTERNATE_PLATFORM}.deb"
        with self.assertRaises(updater.UpdateError):
            updater.release_asset(self.release, VERSION, PLATFORM)

    def test_asset_redirect_drops_credentials(self):
        handler = updater.AssetRedirect()
        request = Request("https://api.github.com/example", headers={"Accept": "application/octet-stream"},
                          unverifiable=False)
        request.add_unredirected_header("Authorization", "Bearer test-token")
        safe_host = "https://release-assets.githubusercontent.com/file"
        follow = handler.redirect_request(request, None, 302, "", HTTPMessage(), safe_host)
        self.assertEqual(follow.full_url, safe_host)
        self.assertFalse(follow.has_header("Authorization"))
        for unsafe in ["http://release-assets.githubusercontent.com/file",
                       "https://release-assets.githubusercontent.com.other.example/file",
                       "https://other.example/file"]:
            with self.assertRaises(updater.UpdateError):
                handler.redirect_request(request, None, 302, "", HTTPMessage(), unsafe)

    def test_interrupted_configuration_resumes_for_the_expected_version(self):
        (self.state / "pending-version").write_text(VERSION + "\n", encoding="ascii")
        partial = updater.Installed("install", "half-configured", VERSION)
        complete = updater.Installed("install", "installed", VERSION)
        with patch.object(updater, "installed", return_value=complete), \
             patch.object(updater, "command") as dpkg:
            self.assertEqual(updater.recover_pending(partial), complete)
            dpkg.assert_called_once_with("/usr/bin/dpkg", "--force-confold", "--configure", updater.PACKAGE)
        self.assertFalse((self.state / "pending-version").exists())
        self.assertEqual((self.state / "ready-version").read_text().strip(), VERSION)


if __name__ == "__main__":
    main()
