"""Retrieve a patch release, trusting GitHub's TLS endpoint and the publisher."""

from concurrent.futures import Future
from contextlib import closing
import hashlib
import http.client
import json
import os
import re
import ssl
import stat
from threading import Thread
from time import monotonic
from urllib.parse import urlsplit


_LATEST = "https://api.github.com/repos/El3ssar/foreman/releases/latest"
_DOWNLOAD = "https://github.com/El3ssar/foreman/releases/download"
_ASSET_HOSTS = {"release-assets.githubusercontent.com", "objects.githubusercontent.com"}
_METADATA_LIMIT = 1024 * 1024
_ARCHIVE_LIMIT = 16 * 1024 * 1024
_TIMEOUT = 10
_TOTAL = 30
_NUMBER = r"(?:0|[1-9][0-9]*)"


class InvalidRelease(ValueError):
    """The release cannot be safely used."""


class Unavailable(OSError):
    """The selected source could not be read."""


def _require(condition):
    if not condition:
        raise InvalidRelease("Invalid or incompatible Foreman release")


def _version(value):
    _require(isinstance(value, str) and len(value) <= 100
             and re.fullmatch(rf"{_NUMBER}\.{_NUMBER}\.{_NUMBER}", value))
    return tuple(map(int, value.split(".")))


def _unique(pairs):
    result = dict(pairs)
    _require(len(result) == len(pairs))
    return result


def _invalid_constant(value):
    raise ValueError


def _release(current, read):
    installed = _version(current)
    raw = read("latest.json", _LATEST, _METADATA_LIMIT)
    data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique,
                      parse_constant=_invalid_constant)
    _require(isinstance(data, dict) and data.get("draft") is False
             and data.get("prerelease") is False)
    tag = data.get("tag_name")
    _require(isinstance(tag, str) and tag.startswith("v"))
    version = tag[1:]
    latest = _version(version)
    _require(latest[:2] == installed[:2] and latest >= installed)

    name = f"foreman-{version}.tar.gz"
    url = f"{_DOWNLOAD}/{tag}/{name}"
    assets = data.get("assets")
    _require(isinstance(assets, list))
    match = None
    for asset in assets:
        _require(isinstance(asset, dict) and isinstance(asset.get("name"), str))
        if asset["name"] == name:
            _require(match is None)
            match = asset
    _require(match is not None and match.get("browser_download_url") == url)
    size = match.get("size")
    digest = match.get("digest")
    _require(type(size) is int and 0 < size <= _ARCHIVE_LIMIT)
    _require(isinstance(digest, str) and re.fullmatch("sha256:[0-9a-fA-F]{64}", digest))
    if latest == installed:
        return None

    payload = read(name, url, size)
    _require(len(payload) == size and hashlib.sha256(payload).hexdigest() == digest[7:].lower())
    return version, payload


def _offline(current, directory):
    # Pin both reads to one directory even if its path is replaced.
    _require(os.path.isabs(directory))
    folder = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        def read(name, url, limit):
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            with os.fdopen(os.open(name, flags, dir_fd=folder), "rb") as file:
                info = os.fstat(file.fileno())
                _require(stat.S_ISREG(info.st_mode) and info.st_size <= limit)
                body = file.read(limit + 1)
                _require(len(body) == info.st_size)
                return body

        return _release(current, read)
    finally:
        os.close(folder)


def _redirect(locations):
    _require(len(locations) == 1)
    url = locations[0]
    _require(re.fullmatch(r"[!-~]{1,8192}", url) and "\\" not in url and "#" not in url)
    parts = urlsplit(url)
    _require(parts.scheme == "https" and parts.netloc in _ASSET_HOSTS and parts.path.startswith("/"))
    return url


def _online(current, deadline):
    # Direct connections bypass proxy settings, netrc, cookie jars and auth
    # handlers. Construct the verifying context without enabling TLS key logs.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_default_certs()

    def read(name, url, limit):
        metadata = url == _LATEST
        headers = {"User-Agent": "Foreman", "Accept": "application/vnd.github+json"
                   if metadata else "application/octet-stream"}
        for hop in range(3):
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError
            parts = urlsplit(url)
            target = parts.path + ("?" + parts.query if parts.query else "")
            with closing(http.client.HTTPSConnection(parts.netloc, context=context,
                                                     timeout=min(_TIMEOUT, remaining))) as conn:
                conn.request("GET", target, headers=headers)
                with conn.getresponse() as response:
                    if response.status in (301, 302, 303, 307, 308):
                        _require(not metadata and hop < 2)
                        url = _redirect(response.headers.get_all("Location", []))
                        continue
                    if response.status != 200:
                        raise Unavailable
                    length = response.getheader("Content-Length")
                    if length is not None:
                        _require(re.fullmatch("[0-9]{1,10}", length) and int(length) <= limit)
                    body = response.read(limit + 1)
                    _require(len(body) <= limit and (length is None or len(body) == int(length)))
                    return body

    return _release(current, read)


def _bounded_online(current):
    # Socket timeouts alone do not bound DNS resolution or trickling data.
    result = Future()
    deadline = monotonic() + _TOTAL

    def run():
        try:
            result.set_result(_online(current, deadline))
        except Exception as error:
            result.set_exception(error)

    Thread(target=run, daemon=True).start()
    return result.result(timeout=_TOTAL)


def fetch(current, directory=None):
    """Return (version, verified bytes) or None for a valid current release.

    An explicit absolute fixture directory disables all network access.
    Raise InvalidRelease for rejected data or Unavailable for I/O failures.
    """
    try:
        if directory is not None:
            return _offline(current, directory)
        return _bounded_online(current)
    # Certificate verification errors are both OSError and ValueError.
    except (OSError, http.client.HTTPException):
        failure = Unavailable("Foreman release unavailable")
    except (ValueError, RecursionError):
        failure = InvalidRelease("Invalid or incompatible Foreman release")
    # Leave the handler before raising so signed URLs stay out of __context__.
    raise failure from None
