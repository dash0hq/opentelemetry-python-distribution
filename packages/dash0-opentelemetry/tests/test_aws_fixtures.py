"""The shared AWS detection fixtures, run against :func:`detect_aws`.

Each scenario under ``fixtures/aws`` holds a filesystem root, the environment,
the ECS or IMDS responses, and the exact attributes ``dash0_aws`` must produce.
A local HTTP server plays both metadata endpoints and records every request,
so a scenario without ECS or IMDS responses fails on any call to them.
"""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from json import dumps, loads
from pathlib import Path
from threading import Event, Thread
from time import monotonic
from urllib.parse import urlparse

import pytest
from dash0.opentelemetry.aws_detection import detect_aws
from dash0.opentelemetry.aws_metadata import HttpAwsMetadataClient

_FIXTURES = Path(__file__).parent / "fixtures" / "aws"
_TEST_TIMEOUT_SECONDS = 0.2

# The opt-out variable is read where the distribution adds the detector, not
# by detect_aws, so test_cloud_configuration.py covers this scenario.
_SKIPPED_AT_FUNCTION_LEVEL = {"opt-out"}

_SCENARIOS = sorted(entry.name for entry in _FIXTURES.iterdir() if entry.is_dir())


def _read_json(file):
    return loads(file.read_text(encoding="utf8"))


def _ecs_fixture(directory):
    if not directory.is_dir():
        return None
    behavior = directory / "behavior.json"
    if behavior.is_file():
        return _read_json(behavior)
    return {
        "behavior": "answers",
        "container": (directory / "container.json").read_bytes(),
        "task": (directory / "task.json").read_bytes(),
    }


class _FakeMetadataServer:
    """Serve one scenario's ECS and IMDS responses, and record every request."""

    def __init__(self, ecs, imds):
        self.requests = []
        self._release = Event()
        server = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                server._handle(self)

            def do_PUT(self):
                server._handle(self)

            def log_message(self, *_args):
                pass

        self._ecs = ecs
        self._imds = imds
        self._http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._http.daemon_threads = True
        self._thread = Thread(
            target=self._http.serve_forever, args=(0.01,), daemon=True
        )

    def __enter__(self):
        self._thread.start()
        return f"http://127.0.0.1:{self._http.server_address[1]}"

    def __exit__(self, *_exc):
        self._release.set()
        self._http.shutdown()
        self._http.server_close()

    def _hang(self):
        # Accept the connection and never answer.
        self._release.wait(5)

    def _handle(self, handler):
        url = handler.path
        self.requests.append(f"{handler.command} {url}")
        if url.startswith("/v4/") and self._ecs is not None:
            behavior = self._ecs["behavior"]
            if behavior == "timeout":
                self._hang()
                return
            if behavior == "error":
                self._respond(handler, self._ecs["status"], b"")
                return
            body = (
                self._ecs["task"] if url.endswith("/task") else self._ecs["container"]
            )
            self._respond(handler, 200, body)
            return
        if url.startswith("/latest/") and self._imds is not None:
            if self._imds["behavior"] == "timeout":
                self._hang()
                return
            if handler.command == "PUT" and url == "/latest/api/token":
                self._respond(handler, 200, self._imds["token"].encode())
                return
            route = self._imds.get("routes", {}).get(url)
            token = handler.headers.get("X-aws-ec2-metadata-token")
            if (
                handler.command == "GET"
                and route is not None
                and token == self._imds["token"]
            ):
                body = route if isinstance(route, str) else dumps(route)
                self._respond(handler, 200, body.encode())
                return
        self._respond(handler, 404, b"")

    @staticmethod
    def _respond(handler, status, body):
        handler.send_response(status)
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)


def test_the_fixtures_are_present():
    assert "ec2-nitro-al2023-x86" in _SCENARIOS


@pytest.mark.parametrize(
    "scenario", [s for s in _SCENARIOS if s not in _SKIPPED_AT_FUNCTION_LEVEL]
)
def test_scenario(scenario):
    directory = _FIXTURES / scenario
    ecs = _ecs_fixture(directory / "ecs-metadata-v4")
    imds_file = directory / "imds.json"
    imds = _read_json(imds_file) if imds_file.is_file() else None

    server = _FakeMetadataServer(ecs, imds)
    with server as base_url:
        env = dict(_read_json(directory / "env.json"))
        if env.get("ECS_CONTAINER_METADATA_URI_V4"):
            uri_path = urlparse(env["ECS_CONTAINER_METADATA_URI_V4"]).path
            env["ECS_CONTAINER_METADATA_URI_V4"] = base_url + uri_path
        env["AWS_EC2_METADATA_SERVICE_ENDPOINT"] = base_url

        started = monotonic()
        attributes = detect_aws(
            str(directory / "root"),
            env,
            HttpAwsMetadataClient(
                ecs_timeout=_TEST_TIMEOUT_SECONDS,
                imds_timeout=_TEST_TIMEOUT_SECONDS,
            ),
        )
        elapsed = monotonic() - started

    assert attributes == _read_json(directory / "expected.json")
    assert elapsed < _TEST_TIMEOUT_SECONDS * 2
    if ecs is None:
        assert not [r for r in server.requests if "/v4/" in r]
    if imds is None:
        assert not [r for r in server.requests if "/latest/" in r]


def test_the_client_bypasses_a_configured_proxy(monkeypatch):
    for variable in ("HTTP_PROXY", "http_proxy", "ALL_PROXY"):
        monkeypatch.setenv(variable, "http://127.0.0.1:9")
    test_scenario("ec2-container-imds-answers")
