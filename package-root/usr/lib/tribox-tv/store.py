"""Read and validate the Trit Store catalog without exposing credentials to the UI."""

import json
import re
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import HTTPRedirectHandler, Request, build_opener

MAX_CATALOG = 65536
REPO_NAME = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
APP_ID = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
CATALOG_PATH = re.compile(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*")
TOKEN_FILE = Path("/etc/tribox-tv/github-token")


class CatalogError(ValueError):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *_args):
        return None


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
            clean[app_id] = fields
    except (TypeError, ValueError, KeyError, AttributeError, RecursionError) as error:
        raise CatalogError("The repository catalog has an invalid format.") from error
    return list(clean.values())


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
