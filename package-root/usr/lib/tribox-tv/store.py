"""Read and validate the Trit Store catalog without exposing credentials to the UI."""

import json
import re
from pathlib import Path
import socket
import subprocess
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

MAX_CATALOG = 65536
REPO_NAME = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
APP_ID = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
CATALOG_PATH = re.compile(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*")
APP_VERSION = re.compile(r"(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}")
APP_REPOSITORY = "crispenkellyinventions/Tribox-Apps"
APP_CATALOG = "catalog.json"
APP_RAW = f"https://raw.githubusercontent.com/{APP_REPOSITORY}/refs/heads/main"
INSTALL_SOCKET = "/run/tribox-store-install.sock"
UPDATE_REQUEST = "UPDATE"
CHROME = "/usr/bin/google-chrome-stable"
TOKEN_FILE = Path("/etc/tribox-tv/github-token")


class CatalogError(ValueError):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *_args):
        return None


def app_package(app_id):
    return f"tribox-{app_id}"


def package_info(app):
    package = app["package"]
    digest = package["sha256"]
    url = package["web_url"]
    icon = package.get("icon", False)
    if (not APP_VERSION.fullmatch(app["version"]) or not re.fullmatch(r"[0-9a-f]{64}", digest)
            or not isinstance(url, str) or len(url) > 2048
            or type(icon) is not bool
            or any(character.isspace() or ord(character) < 32 for character in url)):
        raise ValueError
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or parsed.port is not None):
        raise ValueError
    return {"sha256": digest, "web_url": url, "icon": icon}


def parse_catalog(data):
    if len(data) > MAX_CATALOG:
        raise CatalogError("The catalog is too large.")
    try:
        catalog = json.loads(data)
        apps = catalog["apps"]
        if catalog.get("version") != 1 or not isinstance(apps, list) or len(apps) > 100:
            raise ValueError
        clean = {}
        for app in apps:
            app_id = app["id"]
            if not isinstance(app_id, str) or len(app_id) > 70 or not APP_ID.fullmatch(app_id) or app_id in clean:
                raise ValueError
            fields = {"id": app_id}
            for key, limit in (("name", 80), ("description", 350), ("version", 35)):
                value = app[key]
                if not isinstance(value, str) or not value.strip() or len(value) > limit:
                    raise ValueError
                fields[key] = value
            if "package" in app:
                fields["package"] = package_info(app)
            clean[app_id] = fields
    except (TypeError, ValueError, KeyError, AttributeError, RecursionError) as error:
        raise CatalogError("The repository catalog has an invalid format.") from error
    return list(clean.values())


def installed_versions():
    try:
        result = subprocess.run(
            ("/usr/bin/dpkg-query", "-W", "-f=${Package}\t${db:Status-Status}\t${Version}\n",
             "tribox-*", "google-chrome-stable"),
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return {}
    versions = {}
    for line in result.stdout.splitlines():
        fields = line.split("\t")
        if len(fields) == 3 and fields[1] == "installed":
            versions[fields[0]] = fields[2]
    return versions


def request_install(app_id):
    return installer_request(
        app_id, "Installation is taking longer than expected. Refresh to check its status."
    )


def request_update():
    return installer_request(
        UPDATE_REQUEST, "The update is taking longer than expected. It can finish in the background."
    )


def installer_request(request, timeout_message):
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(900)
            connection.connect(INSTALL_SOCKET)
            connection.sendall(request.encode("ascii") + b"\n")
            with connection.makefile("rb") as source:
                response = json.loads(source.readline(2048))
        if (type(response["ok"]) is not bool or not isinstance(response["message"], str)
                or len(response["message"]) > 250):
            raise ValueError
        return response["ok"], response["message"]
    except TimeoutError:
        return False, timeout_message
    except (OSError, ValueError, KeyError, TypeError):
        return False, "The Tribox installer is unavailable. Try again shortly."


def fetch_catalog(repository, path):
    if (not REPO_NAME.fullmatch(repository) or not CATALOG_PATH.fullmatch(path)
            or any(segment in (".", "..") for segment in (repository + "/" + path).split("/"))):
        raise CatalogError("The repository or catalog path is invalid.")
    headers = {
        "Accept": "application/vnd.github.raw+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "Tribox",
    }
    try:
        if TOKEN_FILE.is_file():
            token = TOKEN_FILE.read_text(encoding="utf-8").strip()
            if token and (len(token) > 1024 or not re.fullmatch(r"[A-Za-z0-9_-]+", token)):
                raise CatalogError("The GitHub access token file is invalid.")
            if token:
                headers["Authorization"] = "Bearer " + token
        url = f"https://api.github.com/repos/{repository}/contents/{quote(path, safe='/')}"
        with build_opener(NoRedirect()).open(Request(url, headers=headers), timeout=6) as response:
            return parse_catalog(response.read(MAX_CATALOG + 1))
    except HTTPError as error:
        if error.code in (401, 403, 404):
            raise CatalogError("GitHub catalog unavailable. Check repository access.") from error
        raise CatalogError("GitHub could not load the app catalog.") from error
    except UnicodeError as error:
        raise CatalogError("The GitHub access token file is invalid.") from error
    except (URLError, OSError) as error:
        raise CatalogError("Could not reach the catalog. Check the network connection.") from error
