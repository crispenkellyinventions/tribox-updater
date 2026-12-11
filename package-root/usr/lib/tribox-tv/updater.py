"""Install newer stable Tribox packages from the device's GitHub repository."""

import argparse
from configparser import ConfigParser, Error as ConfigError
from dataclasses import dataclass
import fcntl
from getpass import getpass
import hashlib
import hmac
from http.client import HTTPException
import json
import logging
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

PACKAGE = "tribox-tv-update"
CONFIG = Path("/etc/tribox-tv/updater.ini")
TOKEN = Path("/etc/tribox-tv/updater-token")
STATE = Path("/var/lib/tribox-updater")
API = "https://api.github.com"
REPOSITORY = re.compile(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}")
VERSION = re.compile(r"(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}")
GITHUB_TOKEN = re.compile(r"[A-Za-z0-9_-]{16,512}")
SHA256 = re.compile(r"sha256:([0-9a-f]{64})")
ASSET_HOSTS = {"release-assets.githubusercontent.com", "objects.githubusercontent.com",
               "github-releases.githubusercontent.com"}
METADATA_LIMIT = 1024 * 1024
PACKAGE_LIMIT = 256 * 1024 * 1024
RECOVERABLE = {"unpacked", "half-configured"}
APT_ENV = {**os.environ, "DEBIAN_FRONTEND": "noninteractive", "NEEDRESTART_MODE": "l"}


class UpdateError(Exception):
    """An update could not be verified or applied."""


@dataclass(frozen=True)
class Installed:
    selection: str
    status: str
    version: str


@dataclass(frozen=True)
class Asset:
    name: str
    id: int
    size: int
    sha256: str


class AssetRedirect(HTTPRedirectHandler):
    """Keep credentials at the API and redirects on GitHub's HTTPS asset hosts."""

    def redirect_request(self, request, fp, code, message, headers, new_url):
        destination = urlsplit(new_url)
        if (request.get_header("Accept") != "application/octet-stream"
                or destination.scheme != "https" or destination.netloc not in ASSET_HOSTS):
            raise UpdateError("GitHub returned an unexpected redirect.")
        return Request(new_url, headers={"Accept": "application/octet-stream",
                                         "User-Agent": "Tribox-Updater"})


def repository_name():
    config = ConfigParser(interpolation=None)
    with CONFIG.open(encoding="utf-8") as source:
        config.read_file(source)
    name = config.get("updates", "repository").strip()
    if not REPOSITORY.fullmatch(name) or any(part in {".", ".."} for part in name.split("/")):
        raise UpdateError("Set the GitHub repository in /etc/tribox-tv/updater.ini.")
    return name


def github_token():
    try:
        info = TOKEN.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
        raise UpdateError("Set /etc/tribox-tv/updater-token to root ownership and mode 0600.")
    if info.st_size > 520:
        raise UpdateError("The updater token has an invalid format.")
    value = TOKEN.read_text(encoding="ascii").strip()
    if not GITHUB_TOKEN.fullmatch(value):
        raise UpdateError("The updater token has an invalid format.")
    return value


class GitHub:
    def __init__(self, repository, token):
        self.release_api = f"{API}/repos/{repository}/releases"
        self.token = token
        self.opener = build_opener(AssetRedirect())

    def open(self, suffix, accept):
        request = Request(self.release_api + suffix, headers={
            "Accept": accept,
            "User-Agent": "Tribox-Updater",
            "X-GitHub-Api-Version": "2022-11-28",
        })
        if self.token:
            request.add_unredirected_header("Authorization", f"Bearer {self.token}")
        try:
            return self.opener.open(request, timeout=25)
        except HTTPError as error:
            code = error.code
            error.close()
            if code in {401, 403, 404}:
                raise UpdateError(
                    f"GitHub returned HTTP {code}. Check repository access and published releases."
                ) from None
            raise UpdateError(f"GitHub returned HTTP {code}.") from None
        except (URLError, OSError, HTTPException):
            raise UpdateError("Could not reach GitHub. The timer will retry.") from None

    def latest(self):
        with self.open("/latest", "application/vnd.github+json") as response:
            body = response.read(METADATA_LIMIT + 1)
        if len(body) > METADATA_LIMIT:
            raise UpdateError("GitHub release metadata exceeded the size limit.")
        try:
            release = json.loads(body)
            tag = release["tag_name"]
            if (release["draft"] is not False or release["prerelease"] is not False
                    or not isinstance(tag, str) or not tag.startswith("v")
                    or not VERSION.fullmatch(tag[1:])):
                raise ValueError
        except (ValueError, KeyError, TypeError, RecursionError):
            raise UpdateError("Expected a published stable GitHub release tagged vMAJOR.MINOR.PATCH.") from None
        return tag[1:], release

    def download(self, asset, destination):
        digest = hashlib.sha256()
        count = 0
        with self.open(f"/assets/{asset.id}", "application/octet-stream") as response:
            with destination.open("xb") as output:
                for block in iter(lambda: response.read(65536), b""):
                    count += len(block)
                    if count > asset.size:
                        raise UpdateError("The download exceeded the release asset size.")
                    digest.update(block)
                    output.write(block)
        if count != asset.size or not hmac.compare_digest(digest.hexdigest(), asset.sha256):
            raise UpdateError("The downloaded package failed SHA-256 verification.")


def release_asset(release, version, architecture):
    names = (
        f"Tribox_TV_Update_{version}_{architecture}.deb",
        f"Tribox_TV_Update_{version}.deb",
    )
    try:
        assets = release["assets"]
        expected = next(name for name in names if any(item.get("name") == name for item in assets))
        asset, = [item for item in assets if item.get("name") == expected]
        digest = SHA256.fullmatch(asset["digest"])
        size = asset["size"]
        identifier = asset["id"]
        if (not digest or asset["state"] != "uploaded" or type(size) is not int
                or not 0 < size <= PACKAGE_LIMIT or type(identifier) is not int or identifier <= 0):
            raise ValueError
    except (KeyError, TypeError, ValueError, AttributeError, StopIteration):
        raise UpdateError("The release has no matching Tribox package with a SHA-256 digest.") from None
    return Asset(expected, identifier, size, digest[1])


def command(*args, quiet=False):
    if quiet:
        return subprocess.check_output(args, text=True, stderr=subprocess.PIPE).strip()
    subprocess.run(args, check=True, env=APT_ENV)


def installed():
    fields = command(
        "/usr/bin/dpkg-query", "-W", "-f=${db:Status-Want}|${db:Status-Status}|${Version}",
        PACKAGE, quiet=True,
    ).split("|")
    if len(fields) != 3 or not fields[-1]:
        raise UpdateError("Install the Tribox TV package before running the updater.")
    return Installed(*fields)


def is_newer(version, current):
    result = subprocess.run(["/usr/bin/dpkg", "--compare-versions", version, "gt", current],
                            check=False)
    if result.returncode not in {0, 1}:
        raise UpdateError("Could not compare the release and installed Debian versions.")
    return result.returncode == 0


def verify_package(path, version, architecture):
    # Inspect the package before allowing APT to execute its maintainer scripts.
    result = command("/usr/bin/dpkg-deb", "--field", str(path), "Package", "Version",
                     "Architecture", quiet=True)
    fields = dict(line.split(": ", 1) for line in result.splitlines() if ": " in line)
    if (fields.get("Package") != PACKAGE or fields.get("Version") != version
            or fields.get("Architecture") not in {architecture, "all"}):
        raise UpdateError("The package name, version, or architecture does not match the release.")


def atomic_text(path, text, permissions=0o644):
    with NamedTemporaryFile(dir=path.parent, mode="w", encoding="ascii", delete=False) as output:
        temporary = Path(output.name)
        try:
            os.fchmod(output.fileno(), permissions)
            output.write(text)
            output.flush()
            os.fsync(output.fileno())
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def apply_package(path, version):
    pending = STATE / "pending-version"
    atomic_text(pending, version + "\n")
    command("/usr/bin/apt-get", "-y", "--no-remove", "--only-upgrade",
            "-o", "DPkg::Lock::Timeout=90", "-o", "DPkg::Options::=--force-confold",
            "-o", "Acquire::Retries=2", "-o", "Acquire::http::Timeout=30",
            "-o", "Acquire::https::Timeout=30", "install", str(path))
    finish_install(version)


def finish_install(version):
    current = installed()
    if current.status != "installed" or current.version != version:
        raise UpdateError("APT did not finish configuring the expected Tribox version.")
    atomic_text(STATE / "ready-version", version + "\n")
    (STATE / "pending-version").unlink(missing_ok=True)
    logging.info("Tribox %s is installed.", version)


def recover_pending(current):
    try:
        version = (STATE / "pending-version").read_text(encoding="ascii").strip()
    except FileNotFoundError:
        return current
    if not VERSION.fullmatch(version) or is_newer(current.version, version):
        (STATE / "pending-version").unlink(missing_ok=True)
        return current
    if version == current.version:
        if current.status in RECOVERABLE:
            logging.info("Resuming configuration of Tribox %s.", version)
            command("/usr/bin/dpkg", "--force-confold", "--configure", PACKAGE)
        finish_install(version)
        return installed()
    return current


def update(check_only=False):
    current = installed()
    if current.selection == "hold":
        logging.info("Tribox is held at %s.", current.version)
        return
    if current.selection != "install":
        raise UpdateError("Tribox is not selected for installation.")
    if not check_only:
        current = recover_pending(current)
    if current.status != "installed":
        raise UpdateError("Finish the existing Tribox package installation before updating.")

    github = GitHub(repository_name(), github_token())
    version, release = github.latest()
    if not is_newer(version, current.version):
        logging.info("Tribox %s is current (GitHub release %s).", current.version, version)
        return

    architecture = command("/usr/bin/dpkg", "--print-architecture", quiet=True)
    asset = release_asset(release, version, architecture)
    logging.info("Tribox %s is available (installed %s).", version, current.version)
    if check_only:
        return

    with TemporaryDirectory(prefix="download-", dir=STATE) as directory:
        folder = Path(directory)
        folder.chmod(0o755)  # Allow APT's downloader to read the verified local package.
        path = folder / asset.name
        github.download(asset, path)
        verify_package(path, version, architecture)
        if installed() != current:
            logging.info("Tribox changed during download. The timer will check again.")
            return
        apply_package(path, version)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="check GitHub without installing")
    mode.add_argument("--set-token", action="store_true",
                      help="enter the repository's read-only token without echoing it")
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.error("run with sudo")
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        if args.set_token:
            if not sys.stdin.isatty():
                raise UpdateError("Run this command from an interactive terminal.")
            token = getpass("GitHub updater token: ").strip()
            if not GITHUB_TOKEN.fullmatch(token):
                raise UpdateError("The updater token has an invalid format.")
            atomic_text(TOKEN, token + "\n", permissions=0o600)
            logging.info("GitHub updater token saved.")
            return 0

        STATE.mkdir(mode=0o755, exist_ok=True)
        with (STATE / "update.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                logging.info("Another Tribox update check is running.")
                return 0
            update(args.check)
    except UpdateError as error:
        logging.error("%s", error)
        return 1
    except subprocess.CalledProcessError as error:
        logging.error("%s exited with status %s. See the package manager output.",
                      Path(error.cmd[0]).name, error.returncode)
        return 1
    except (ConfigError, OSError, ValueError, HTTPException, EOFError) as error:
        # Avoid logging request URLs, read tokens, or signed download redirects.
        logging.error("Tribox update could not finish (%s).", type(error).__name__)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
