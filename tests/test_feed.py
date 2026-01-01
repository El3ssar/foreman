"""Release retrieval against local files and in-memory HTTP responses."""

from contextlib import chdir
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import ssl
import tempfile
from threading import Event
from time import monotonic
import unittest
from unittest.mock import Mock, patch

from kit import feed


PAYLOAD = b"fixture bytes"
NAME = "foreman-0.3.10.tar.gz"
API = "/repos/El3ssar/foreman/releases/latest"
PATH = "/El3ssar/foreman/releases/download/v0.3.10/" + NAME
URL = "https://github.com" + PATH
CDN = "release-assets.githubusercontent.com"
SIGNED = f"https://{CDN}/github-production-release-asset/42?sig=private-marker"


def response(body=b"", status=200, headers=()):
    wire = f"HTTP/1.1 {status} Fixture\r\n" + "".join(h + "\r\n" for h in headers)
    socket = Mock()
    socket.makefile.return_value = io.BytesIO(wire.encode() + b"\r\n" + body)
    reply = http.client.HTTPResponse(socket)
    reply.begin()
    return reply


class Feed(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("socket.getaddrinfo", side_effect=AssertionError("unexpected DNS")))
        self.connect = self.enterContext(patch("http.client.HTTPSConnection"))
        self.connect.side_effect = AssertionError("unexpected HTTPS")
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.folder = self.base / "selected feed"
        self.folder.mkdir()
        self.manifest = self.folder / "latest.json"
        self.archive = self.folder / NAME
        self.archive.write_bytes(PAYLOAD)
        self.asset = dict(name=NAME, browser_download_url=URL, size=len(PAYLOAD),
                          digest="sha256:" + hashlib.sha256(PAYLOAD).hexdigest())
        self.data = dict(tag_name="v0.3.10", draft=False, prerelease=False,
                         assets=[dict(name="SHA256SUMS"), self.asset])
        self.save()

    def save(self):
        self.manifest.write_text(json.dumps(self.data))

    def local(self, current="0.3.9"):
        return feed.fetch(current, self.folder)

    def serve(self, *responses):
        connections = []
        for reply in responses:
            connection = Mock()
            connection.getresponse.return_value = reply
            connections.append(connection)
        self.connect.side_effect = connections
        return connections

    def test_explicit_directory_only(self):
        with chdir(self.base):
            with self.assertRaises(feed.InvalidRelease):
                feed.fetch("0.3.9", self.folder.name)
            Path(NAME).write_bytes(b"project")
            Path("latest.json").write_text("{}")
            self.assertEqual(self.local(), ("0.3.10", PAYLOAD))
            self.archive.unlink()
            self.assertIsNone(self.local("0.3.10"))
            with self.assertRaises(feed.Unavailable):
                self.local()
            self.manifest.unlink()
            with self.assertRaises(feed.Unavailable):
                self.local()
        self.connect.assert_not_called()

    def test_local_links_and_special_files(self):
        for file in (self.archive, self.manifest):
            outside = self.base / file.name
            file.rename(outside)
            file.symlink_to(outside)
            with self.assertRaises(feed.Unavailable):
                self.local()
            file.unlink()
            os.mkfifo(file)
            with self.assertRaises(feed.InvalidRelease):
                self.local()
            file.unlink()
            outside.rename(file)

    def test_versions(self):
        for current in ("0.3.11", "1.3.0", "0.2.0", "0.4.0", "0.3.09", "0.3", "0.3.9-dev", None):
            with self.subTest(current=current), self.assertRaises(feed.InvalidRelease):
                self.local(current)
        for tag in ("0.3.10", "v0.3.010", "v0.3.10-rc1", "v0.3.10+build", "v0.3.10\n",
                    "v0.3.١٠", "v0.3.11", "v0.3", None):
            self.data["tag_name"] = tag
            self.save()
            with self.subTest(tag=tag), self.assertRaises(feed.InvalidRelease):
                self.local()

    def test_invalid_metadata_including_same_version(self):
        for key in ("draft", "prerelease"):
            for value in (True, 0, None):
                self.manifest.write_text(json.dumps(dict(self.data, **{key: value})))
                with self.assertRaises(feed.InvalidRelease):
                    self.local("0.3.10")
        for assets in (None, {}, [], [None], [self.asset, self.asset]):
            self.manifest.write_text(json.dumps(dict(self.data, assets=assets)))
            with self.assertRaises(feed.InvalidRelease):
                self.local()
        raw = json.dumps(self.data)
        for bad in (raw.replace('"size":', '"size": 1, "size":'),
                    '{"draft": false,' + raw[1:], '{"unused": NaN,' + raw[1:],
                    "[" * 5000, raw + "{}", " " * (1024 * 1024) + raw):
            self.manifest.write_text(bad)
            with self.assertRaises(feed.InvalidRelease):
                self.local()

    def test_asset_contract(self):
        for key, values in {
            "size": (0, -1, True, float(len(PAYLOAD)), "13", 2**40),
            "digest": ("", "sha256:abc", "sha256:" + "0" * 64, "sha256:" + "z" * 64,
                       self.asset["digest"].replace("sha256", "sha512")),
            "name": ("../" + NAME, "other"),
            "browser_download_url": (URL + "?x", URL.replace("https", "http"),
                                     URL.replace("github.com", "wrong.invalid"), URL + "/"),
        }.items():
            for value in (*values, None):
                asset = self.asset.copy()
                if value is None:
                    del asset[key]
                else:
                    asset[key] = value
                self.manifest.write_text(json.dumps(dict(self.data, assets=[asset])))
                with self.subTest(key=key, value=value), self.assertRaises(feed.InvalidRelease):
                    self.local()

    def test_changed_truncated_and_extended(self):
        for payload in (PAYLOAD[:-1], PAYLOAD + b"x", PAYLOAD[:-1] + b"!"):
            self.archive.write_bytes(payload)
            with self.assertRaises(feed.InvalidRelease):
                self.local()
            self.serve(response(self.manifest.read_bytes()), response(payload))
            with self.assertRaises(feed.InvalidRelease):
                feed.fetch("0.3.9")

    def test_fixed_public_requests_with_no_inherited_credentials(self):
        connections = self.serve(response(self.manifest.read_bytes()),
                                 response(status=302, headers=["Location: " + SIGNED]),
                                 response(PAYLOAD, headers=[f"Content-Length: {len(PAYLOAD)}"]))
        (self.base / ".netrc").write_text("default login user password private-marker\n")
        env = dict(HOME=str(self.base), GITHUB_TOKEN="private-marker", GH_TOKEN="private-marker",
                   HTTPS_PROXY="https://private-marker.invalid", FOREMAN_FEED=str(self.folder),
                   SSLKEYLOGFILE=str(self.base / "keys"))
        with patch.dict(os.environ, env, clear=True), chdir(self.folder):
            self.assertEqual(feed.fetch("0.3.9"), ("0.3.10", PAYLOAD))
        self.assertFalse((self.base / "keys").exists())
        self.assertEqual([call.args for call in self.connect.call_args_list],
                         [("api.github.com",), ("github.com",), (CDN,)])
        for call, conn, target in zip(self.connect.call_args_list, connections,
                                      [API, PATH, SIGNED.split(CDN)[1]], strict=True):
            self.assertTrue(0 < call.kwargs["timeout"] <= 30)
            context = call.kwargs["context"]
            self.assertTrue(context.check_hostname)
            self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
            conn.request.assert_called_once()
            request = conn.request.call_args
            self.assertEqual(request.args, ("GET", target))
            self.assertEqual(set(request.kwargs), {"headers"})
            headers = request.kwargs["headers"]
            self.assertEqual(set(headers), {"User-Agent", "Accept"})
            self.assertEqual(headers["User-Agent"], "Foreman")
            self.assertIn(headers["Accept"], ("application/vnd.github+json", "application/octet-stream"))
            conn.close.assert_called_once()

    def test_redirect_boundary_and_limit(self):
        def redirect(*urls):
            return response(status=307, headers=["Location: " + url for url in urls])

        objects = "objects.githubusercontent.com"
        self.serve(response(self.manifest.read_bytes()), redirect(SIGNED),
                   redirect(f"https://{objects}/asset"), response(PAYLOAD))
        self.assertEqual(feed.fetch("0.3.9"), ("0.3.10", PAYLOAD))
        self.assertEqual(self.connect.call_args.args, (objects,))

        self.serve(redirect(SIGNED))
        with self.assertRaises(feed.InvalidRelease):
            feed.fetch("0.3.9")
        for urls in ([], [SIGNED, SIGNED], ["http://" + CDN + "/a"], ["//" + CDN + "/a"],
                     [f"https://{CDN}@wrong.invalid/a"], [f"https://{CDN}.wrong.invalid/a"],
                     [f"https://user@{CDN}/a"], [f"https://{CDN}:444/a"],
                     ["https://unrelated.githubusercontent.com/a"], ["file:///archive"]):
            self.serve(response(self.manifest.read_bytes()), redirect(*urls))
            with self.subTest(urls=urls), self.assertRaises(feed.InvalidRelease):
                feed.fetch("0.3.9")
        self.serve(response(self.manifest.read_bytes()), *(redirect(SIGNED) for _ in range(3)))
        with self.assertRaises(feed.InvalidRelease):
            feed.fetch("0.3.9")

    def test_transport_failures_are_distinct_and_private(self):
        for error in (TimeoutError(SIGNED), ssl.SSLError(SIGNED),
                      ssl.SSLCertVerificationError(SIGNED), http.client.BadStatusLine(SIGNED)):
            connections = self.serve(response(self.manifest.read_bytes()),
                                     response(status=302, headers=["Location: " + SIGNED]), None)
            connections[-1].getresponse.side_effect = error
            with self.assertRaises(feed.Unavailable) as caught:
                feed.fetch("0.3.9")
            self.assertNotIn("private-marker", str(caught.exception))
            self.assertTrue(caught.exception.__suppress_context__)
            self.assertIsNone(caught.exception.__context__)
        self.serve(response(status=503))
        with self.assertRaises(feed.Unavailable):
            feed.fetch("0.3.9")
        self.serve(response(self.manifest.read_bytes()))
        self.assertIsNone(feed.fetch("0.3.10"))

    def test_bounded_http_reads(self):
        for headers in (["Content-Length: 999999999"], ["Content-Length: 1", "Content-Length: 2"]):
            self.serve(response(self.manifest.read_bytes(), headers=headers))
            with self.assertRaises(feed.InvalidRelease):
                feed.fetch("0.3.9")
        self.serve(response(self.manifest.read_bytes() + b" " * (1024 * 1024)))
        with self.assertRaises(feed.InvalidRelease):
            feed.fetch("0.3.9")

    def test_total_timeout_bounds_a_stalled_response(self):
        started, release, closed = Event(), Event(), Event()

        def stalled():
            started.set()
            release.wait(5)
            return response(status=503)

        connection, = self.serve(None)
        connection.getresponse.side_effect = stalled
        connection.close.side_effect = closed.set
        with patch.object(feed, "_TOTAL", 0.2), patch.object(ssl, "SSLContext"):
            start = monotonic()
            try:
                with self.assertRaises(feed.Unavailable):
                    feed.fetch("0.3.9")
                self.assertTrue(started.is_set())
                self.assertLess(monotonic() - start, 1)
                self.assertFalse(closed.is_set())
            finally:
                release.set()
                self.assertTrue(closed.wait(2))

    def test_deadline_is_shared_by_manifest_and_download(self):
        self.serve(response(self.manifest.read_bytes()))
        with patch.object(feed, "monotonic", side_effect=[0, 1, feed._TOTAL + 1]):
            with self.assertRaises(feed.Unavailable):
                feed.fetch("0.3.9")
        self.connect.assert_called_once()
