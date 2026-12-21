"""Handle local Tribox update requests and install verified Store packages."""

import fcntl
import hashlib
import hmac
from http.client import HTTPException
import json
import logging
from pathlib import Path
import socket
import subprocess
from tempfile import TemporaryDirectory
from urllib.error import URLError
from urllib.request import Request, build_opener

from store import (
    APP_CATALOG, APP_ID, APP_RAW, MAX_CATALOG, UPDATE_REQUEST, CatalogError, NoRedirect,
    app_package, installed_versions, parse_catalog,
)
from updater import PACKAGE_LIMIT, UpdateError, command, is_newer

STATE = Path("/var/lib/tribox-store")
GOOGLE_KEY = Path(__file__).resolve().with_name("google-linux-signing.asc")
GOOGLE_REPOSITORY = "https://dl.google.com/linux/chrome/deb/"
CHROME_PACKAGE = "google-chrome-stable"
APT_OPTIONS = (
    "-o", "Acquire::Retries=2", "-o", "Acquire::http::Timeout=30",
    "-o", "Acquire::https::Timeout=30",
)


class InstallError(Exception):
    """An app could not be verified or installed."""


def open_store_file(path):
    request = Request(f"{APP_RAW}/{path}", headers={"User-Agent": "Trit-Store"})
    return build_opener(NoRedirect()).open(request, timeout=25)


def published_app(app_id):
    with open_store_file(APP_CATALOG) as source:
        catalog = parse_catalog(source.read(MAX_CATALOG + 1))
    entry = next((app for app in catalog if app["id"] == app_id and "package" in app), None)
    if entry is None:
        raise InstallError("This app has no installable package in Tribox-Apps.")
    return entry


def package_metadata(path):
    fields = command("/usr/bin/dpkg-deb", "-f", str(path),
                     "Package", "Version", "Architecture", quiet=True)
    return dict(line.split(": ", 1) for line in fields.splitlines() if ": " in line)


def download_app(entry, directory, architecture):
    name = app_package(entry["id"])
    version = entry["version"]
    filename = f"{name}_{version}_all.deb"
    artifact = directory / filename
    digest = hashlib.sha256()
    size = 0
    with open_store_file(f"downloads/{filename}") as source, artifact.open("xb") as target:
        for block in iter(lambda: source.read(65536), b""):
            size += len(block)
            if size > PACKAGE_LIMIT:
                raise InstallError("The app package exceeded the download limit.")
            digest.update(block)
            target.write(block)
    if not hmac.compare_digest(digest.hexdigest(), entry["package"]["sha256"]):
        raise InstallError("The app download failed verification. Refresh the Store and try again.")
    fields = package_metadata(artifact)
    if (fields.get("Package") != name or fields.get("Version") != version
            or fields.get("Architecture") not in {architecture, "all"}):
        raise InstallError("The app package information does not match the listing.")
    return artifact


def download_chrome(directory, architecture):
    if architecture not in {"arm64", "amd64"}:
        raise InstallError("Google Chrome is unavailable for this Tribox architecture.")
    sources = directory / "chrome.list"
    sources.write_text(
        f"deb [arch={architecture} signed-by={GOOGLE_KEY}] {GOOGLE_REPOSITORY} stable main\n",
        encoding="ascii",
    )
    lists = directory / "lists"
    lists.mkdir()
    apt = (
        "/usr/bin/apt-get", *APT_OPTIONS, "-o", f"Dir::Etc::sourcelist={sources}",
        "-o", "Dir::Etc::sourceparts=-", "-o", f"Dir::State::lists={lists}",
        "-o", "Dir::Cache::pkgcache=", "-o", "Dir::Cache::srcpkgcache=",
    )
    command(*apt, "-o", "APT::Update::Error-Mode=any", "update")
    # APT authenticates the repository with Google's key and checks the archive hashes.
    subprocess.run((*apt, "download", f"{CHROME_PACKAGE}:{architecture}"),
                   cwd=directory, check=True)
    archives = list(directory.glob(f"{CHROME_PACKAGE}_*.deb"))
    if len(archives) != 1:
        raise InstallError("The signed Chrome repository returned no matching package.")
    fields = package_metadata(archives[0])
    if fields.get("Package") != CHROME_PACKAGE or fields.get("Architecture") != architecture:
        raise InstallError("The Chrome package does not match this Tribox.")
    return archives[0]


def install_app(app_id):
    with (STATE / "install.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise InstallError("Another Trit Store app is installing. Try again when it finishes.") from None
        entry = published_app(app_id)
        package = app_package(app_id)
        versions = installed_versions()
        current = versions.get(package)
        chrome_installed = CHROME_PACKAGE in versions
        app_needed = not current or is_newer(entry["version"], current)
        if not app_needed and chrome_installed:
            return f'{entry["name"]} is ready to open.'
        architecture = command("/usr/bin/dpkg", "--print-architecture", quiet=True)
        with TemporaryDirectory(dir=STATE) as staging:
            directory = Path(staging)
            directory.chmod(0o755)
            targets = []
            if app_needed:
                targets.append(download_app(entry, directory, architecture))
            if not chrome_installed:
                targets.append(download_chrome(directory, architecture))
                command("/usr/bin/apt-get", *APT_OPTIONS, "update")
            command("/usr/bin/apt-get", *APT_OPTIONS, "-y", "--no-remove",
                    "-o", "DPkg::Lock::Timeout=90", "-o", "DPkg::Options::=--force-confold",
                    "install", *(str(target) for target in targets))
        versions = installed_versions()
        if (not versions.get(package) or is_newer(entry["version"], versions[package])
                or CHROME_PACKAGE not in versions):
            raise InstallError("APT did not finish installing the app. Try again.")
        return f'{entry["name"]} is ready to open.'


def reply_to(connection):
    connection.settimeout(8)
    with connection.makefile("rb") as source:
        line = source.readline(72)
    try:
        app_id = line.rstrip(b"\n").decode("ascii")
    except UnicodeDecodeError:
        app_id = ""
    connection.settimeout(None)
    try:
        if line == UPDATE_REQUEST.encode("ascii") + b"\n":
            command("/usr/bin/systemctl", "start", "tribox-update.service")
            message = "The Tribox update check finished."
        elif line.endswith(b"\n") and len(app_id) <= 70 and APP_ID.fullmatch(app_id):
            message = install_app(app_id)
        else:
            raise InstallError("The requested app ID is invalid.")
        response = {"ok": True, "message": message}
    except (CatalogError, InstallError, UpdateError) as error:
        logging.warning("Store installation failed: %s", error)
        response = {"ok": False, "message": str(error)}
    except (URLError, OSError, HTTPException, subprocess.SubprocessError):
        logging.exception("Store installation failed")
        response = {"ok": False, "message": "Download or installation failed. Check the connection and try again."}
    connection.sendall(json.dumps(response, ensure_ascii=True).encode("ascii") + b"\n")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    with socket.socket(fileno=0) as client:
        try:
            reply_to(client)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            logging.info("The Store client disconnected.")
