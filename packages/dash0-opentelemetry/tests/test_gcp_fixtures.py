"""The shared GCP detection fixtures, run against :func:`detect_gcp`.

Each scenario under ``fixtures/gcp`` holds a filesystem root, the environment,
how the metadata server behaves, and the exact attributes ``dash0_gcp`` must
produce. A local HTTP server plays the metadata server and records every
request, so a scenario without ``metadata.json`` fails on any call to it.
"""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from json import loads
from pathlib import Path
from threading import Event, Thread
from time import monotonic

import pytest
from dash0.opentelemetry.gcp_detection import detect_gcp
from dash0.opentelemetry.gcp_metadata import HttpGcpMetadataClient

_FIXTURES = Path(__file__).parent / "fixtures" / "gcp"
_TEST_TIMEOUT_SECONDS = 0.2
_PATH_PREFIX = "/computeMetadata/v1/"

# The opt-out variable is read where the distribution adds the detector, not
# by detect_gcp, so the configuration tests cover this scenario.
_SKIPPED_AT_FUNCTION_LEVEL = {"opt-out"}

_SCENARIOS = sorted(entry.name for entry in _FIXTURES.iterdir() if entry.is_dir())


def _read_json(file):
    return loads(file.read_text(encoding="utf8"))


class _HttpServer(ThreadingHTTPServer):
    # The client opens one connection per path at once, more than the default
    # backlog of 5, and a dropped connection is retried only after a second.
    request_queue_size = 64


class _FakeMetadataServer:
    """Serve one scenario's metadata server answers, and record every request."""

    def __init__(self, metadata):
        self.requests = []
        self._metadata = metadata
        self._release = Event()
        server = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                server._handle(self)

            def log_message(self, *_args):
                pass

        self._http = _HttpServer(("127.0.0.1", 0), Handler)
        self._http.daemon_threads = True
        self._thread = Thread(
            target=self._http.serve_forever, args=(0.01,), daemon=True
        )

    def __enter__(self):
        self._thread.start()
        return f"127.0.0.1:{self._http.server_address[1]}"

    def __exit__(self, *_exc):
        self._release.set()
        self._http.shutdown()
        self._http.server_close()

    def _handle(self, handler):
        url = handler.path
        self.requests.append(f"{handler.command} {url}")
        metadata = self._metadata
        if metadata is None or metadata.get("timeout"):
            # Accept the connection and never answer.
            self._release.wait(5)
            return
        flavor = metadata.get("flavor", True)
        if handler.headers.get("Metadata-Flavor") != "Google":
            self._respond(handler, 403, b"", flavor)
            return
        path = ""
        if url.startswith(_PATH_PREFIX) and "?" not in url:
            path = url[len(_PATH_PREFIX) :]
        error = metadata.get("errors", {}).get(path)
        body = metadata.get("responses", {}).get(path)
        if error is not None:
            self._respond(handler, error, b"", flavor)
        elif body is not None:
            self._respond(handler, 200, body.encode(), flavor)
        else:
            self._respond(handler, 404, b"", flavor)

    @staticmethod
    def _respond(handler, status, body, flavor):
        handler.send_response(status)
        if flavor:
            handler.send_header("Metadata-Flavor", "Google")
        handler.send_header("Content-Type", "text/plain")
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)


def test_the_fixtures_are_present():
    assert "gce-debian12-x86" in _SCENARIOS


@pytest.mark.parametrize(
    "scenario", [s for s in _SCENARIOS if s not in _SKIPPED_AT_FUNCTION_LEVEL]
)
def test_scenario(scenario):
    directory = _FIXTURES / scenario
    metadata_file = directory / "metadata.json"
    metadata = _read_json(metadata_file) if metadata_file.is_file() else None

    server = _FakeMetadataServer(metadata)
    with server as host:
        env = dict(_read_json(directory / "env.json"))
        env["GCE_METADATA_HOST"] = host

        started = monotonic()
        attributes = detect_gcp(
            str(directory / "root"),
            env,
            HttpGcpMetadataClient(timeout=_TEST_TIMEOUT_SECONDS),
        )
        elapsed = monotonic() - started

    expected = _read_json(directory / "expected.json")
    assert attributes == expected
    # bool is an int, so compare types too: the task index has to be an integer.
    assert {key: type(value) for key, value in attributes.items()} == {
        key: type(value) for key, value in expected.items()
    }
    assert elapsed < _TEST_TIMEOUT_SECONDS * 2
    if metadata is None:
        assert server.requests == []
    assert [request for request in server.requests if "?" in request] == []


def test_the_client_bypasses_a_configured_proxy(monkeypatch):
    for variable in ("HTTP_PROXY", "http_proxy", "ALL_PROXY"):
        monkeypatch.setenv(variable, "http://127.0.0.1:9")
    test_scenario("gce-debian12-x86")
