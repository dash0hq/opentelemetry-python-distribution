"""The rules of :func:`detect_gcp`, against a fake root and a fake metadata client."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest
from dash0.opentelemetry.gcp_detection import (
    CLOUD_RUN_JOB,
    CLOUD_RUN_SERVICE,
    COMPUTE_ENGINE,
    KUBERNETES,
    OUT_OF_SCOPE,
    detect_gcp,
    gcp_platform,
)
from dash0.opentelemetry.gcp_metadata import HttpGcpMetadataClient

_PROJECT = "my-project"
_ZONE = "us-central1-a"

_GOOGLE_DMI = {
    "sys/class/dmi/id/sys_vendor": "Google\n",
    "sys/class/dmi/id/product_name": "Google Compute Engine\n",
}

_KUBERNETES_HOSTS = {
    "etc/hosts": "# Kubernetes-managed hosts file.\n127.0.0.1\tlocalhost\n",
}

_COMPUTE_ENGINE_ANSWERS = {
    "project/project-id": _PROJECT,
    "instance/id": "1234567890123456789",
    "instance/zone": f"projects/123456789012/zones/{_ZONE}",
    "instance/name": "my-vm",
    "instance/hostname": f"my-vm.{_ZONE}.c.{_PROJECT}.internal",
    "instance/machine-type": "projects/123456789012/machineTypes/e2-small",
    "instance/image": "projects/debian-cloud/global/images/debian-12-v20261208",
}

_EXPECTED_COMPUTE_ENGINE = {
    "cloud.provider": "gcp",
    "cloud.platform": "gcp_compute_engine",
    "cloud.account.id": _PROJECT,
    "cloud.availability_zone": _ZONE,
    "cloud.region": "us-central1",
    "cloud.resource_id": (
        f"//compute.googleapis.com/projects/{_PROJECT}/zones/{_ZONE}/instances/my-vm"
    ),
    "host.id": "1234567890123456789",
    "host.name": "my-vm",
    "host.type": "e2-small",
    "host.image.name": "debian-12-v20261208",
    "gcp.gce.instance.name": "my-vm",
    "gcp.gce.instance.hostname": f"my-vm.{_ZONE}.c.{_PROJECT}.internal",
}

_CLOUD_RUN_ANSWERS = {
    "project/project-id": _PROJECT,
    "instance/id": "0087244a80f4e1b8c7d2",
    "instance/region": "projects/123456789012/regions/us-central1",
    "instance/zone": "projects/123456789012/zones/us-central1-1",
    "instance/name": "must-not-be-used",
}

_SERVICE_ENV = {
    "K_SERVICE": "my-service",
    "K_REVISION": "my-service-00001-abc",
    "K_CONFIGURATION": "my-service",
}

_EXPECTED_SERVICE = {
    "cloud.provider": "gcp",
    "cloud.platform": "gcp_cloud_run",
    "cloud.account.id": _PROJECT,
    "cloud.region": "us-central1",
    "cloud.resource_id": (
        f"//run.googleapis.com/projects/{_PROJECT}/locations/us-central1"
        "/services/my-service"
    ),
    "faas.name": "my-service",
    "faas.version": "my-service-00001-abc",
    "faas.instance": "0087244a80f4e1b8c7d2",
}

_JOB_ENV = {
    "CLOUD_RUN_JOB": "my-job",
    "CLOUD_RUN_EXECUTION": "my-job-abcde",
    "CLOUD_RUN_TASK_INDEX": "3",
    "CLOUD_RUN_TASK_ATTEMPT": "0",
    "CLOUD_RUN_TASK_COUNT": "5",
}


class _FakeMetadataClient:
    def __init__(self, answers=None, error=None):
        self.calls = []
        self._answers = answers or {}
        self._error = error

    def get(self, base_url, paths):
        self.calls.append((base_url, tuple(paths)))
        if self._error is not None:
            raise self._error
        return {path: self._answers[path] for path in paths if path in self._answers}


@pytest.fixture
def root(tmp_path):
    def build(files):
        for name, content in files.items():
            target = tmp_path / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf8")
        return str(tmp_path)

    return build


class TestGcpPlatform:
    @pytest.mark.parametrize(
        ("files", "env", "expected"),
        [
            ({}, {}, None),
            (_GOOGLE_DMI, {}, COMPUTE_ENGINE),
            (_GOOGLE_DMI, {"KUBERNETES_SERVICE_HOST": "10.0.0.1"}, KUBERNETES),
            ({**_GOOGLE_DMI, **_KUBERNETES_HOSTS}, {}, KUBERNETES),
            (_GOOGLE_DMI, {"FUNCTION_TARGET": "handler"}, OUT_OF_SCOPE),
            (_GOOGLE_DMI, {"GAE_SERVICE": "default"}, OUT_OF_SCOPE),
            (_GOOGLE_DMI, {"CLOUD_RUN_WORKER_POOL": "pool"}, OUT_OF_SCOPE),
            (_GOOGLE_DMI, {"CLOUD_RUN_INSTANCE": "instance"}, OUT_OF_SCOPE),
            (_GOOGLE_DMI, {"CLOUD_RUN_JOB": "my-job"}, CLOUD_RUN_JOB),
            (_GOOGLE_DMI, _SERVICE_ENV, CLOUD_RUN_SERVICE),
            ({}, {**_SERVICE_ENV, "FUNCTION_TARGET": "handler"}, CLOUD_RUN_SERVICE),
            ({}, {"K_SERVICE": "my-service"}, None),
            ({}, {"GAE_RUNTIME": "python312"}, None),
        ],
    )
    def test_takes_the_first_check_that_matches(self, root, files, env, expected):
        assert gcp_platform(root(files), env) == expected

    def test_kubernetes_goes_before_cloud_run(self, root):
        env = {**_SERVICE_ENV, "KUBERNETES_SERVICE_HOST": "10.0.0.1"}
        assert gcp_platform(root({}), env) == KUBERNETES

    @pytest.mark.parametrize("value", ["", "  "])
    def test_ignores_empty_variables(self, root, value):
        env = {"KUBERNETES_SERVICE_HOST": value, "FUNCTION_TARGET": value}
        assert gcp_platform(root(_GOOGLE_DMI), env) == COMPUTE_ENGINE

    @pytest.mark.parametrize(
        ("product_name", "expected"),
        [
            ("  Google Compute Engine  \n", COMPUTE_ENGINE),
            ("Google", COMPUTE_ENGINE),
            ("Amazon EC2\n", None),
            ("KVM\n", None),
            ("", None),
        ],
    )
    def test_reads_the_dmi_product_name(self, root, product_name, expected):
        files = {"sys/class/dmi/id/product_name": product_name}
        assert gcp_platform(root(files), {}) == expected


class TestComputeEngine:
    def test_reports_the_instance(self, root):
        client = _FakeMetadataClient(_COMPUTE_ENGINE_ANSWERS)

        attributes = detect_gcp(root(_GOOGLE_DMI), {}, client)

        assert attributes == _EXPECTED_COMPUTE_ENGINE
        assert client.calls == [
            (
                "http://169.254.169.254",
                (
                    "project/project-id",
                    "instance/id",
                    "instance/zone",
                    "instance/name",
                    "instance/hostname",
                    "instance/machine-type",
                    "instance/image",
                    "instance/attributes/created-by",
                ),
            )
        ]

    @pytest.mark.parametrize(
        ("host", "base_url"),
        [
            ("metadata.test", "http://metadata.test"),
            (" 10.0.0.1:8080 ", "http://10.0.0.1:8080"),
        ],
    )
    def test_uses_gce_metadata_host(self, root, host, base_url):
        client = _FakeMetadataClient()
        detect_gcp(root(_GOOGLE_DMI), {"GCE_METADATA_HOST": host}, client)
        assert client.calls[0][0] == base_url

    @pytest.mark.parametrize(
        ("created_by", "expected"),
        [
            (
                "projects/123/zones/us-central1-a/instanceGroupManagers/web",
                {
                    "gcp.gce.instance_group_manager.name": "web",
                    "gcp.gce.instance_group_manager.zone": "us-central1-a",
                },
            ),
            (
                "projects/123/regions/us-central1/instanceGroupManagers/web",
                {
                    "gcp.gce.instance_group_manager.name": "web",
                    "gcp.gce.instance_group_manager.region": "us-central1",
                },
            ),
            ("projects/123/zones/us-central1-a/instances/creator", {}),
            ("projects/123/zones/us-central1-a/instanceGroupManagers/web/extra", {}),
            ("prefix/projects/123/zones/z/instanceGroupManagers/web", {}),
        ],
    )
    def test_reports_the_managed_instance_group(self, root, created_by, expected):
        answers = {
            **_COMPUTE_ENGINE_ANSWERS,
            "instance/attributes/created-by": created_by,
        }
        attributes = detect_gcp(root(_GOOGLE_DMI), {}, _FakeMetadataClient(answers))
        assert attributes == {**_EXPECTED_COMPUTE_ENGINE, **expected}

    @pytest.mark.parametrize(
        "missing", ["project/project-id", "instance/zone", "instance/name"]
    )
    def test_needs_project_zone_and_name_for_the_resource_id(self, root, missing):
        answers = dict(_COMPUTE_ENGINE_ANSWERS)
        del answers[missing]
        attributes = detect_gcp(root(_GOOGLE_DMI), {}, _FakeMetadataClient(answers))
        assert "cloud.resource_id" not in attributes

    def test_leaves_out_what_does_not_parse(self, root):
        answers = {
            "instance/zone": "projects/123/zones/",
            "instance/machine-type": "projects/123/machineTypes/",
        }
        attributes = detect_gcp(root(_GOOGLE_DMI), {}, _FakeMetadataClient(answers))
        assert attributes == {
            "cloud.provider": "gcp",
            "cloud.platform": "gcp_compute_engine",
        }

    def test_leaves_out_the_region_of_a_zone_without_a_dash(self, root):
        answers = {"instance/zone": "projects/123/zones/nowhere"}
        attributes = detect_gcp(root(_GOOGLE_DMI), {}, _FakeMetadataClient(answers))
        assert attributes["cloud.availability_zone"] == "nowhere"
        assert "cloud.region" not in attributes

    def test_keeps_the_platform_when_the_client_fails(self, root):
        client = _FakeMetadataClient(error=OSError("unreachable"))
        assert detect_gcp(root(_GOOGLE_DMI), {}, client) == {
            "cloud.provider": "gcp",
            "cloud.platform": "gcp_compute_engine",
        }


class TestCloudRun:
    def test_reports_a_service_and_never_its_zone_or_host(self, root):
        client = _FakeMetadataClient(_CLOUD_RUN_ANSWERS)

        attributes = detect_gcp(root(_GOOGLE_DMI), _SERVICE_ENV, client)

        assert attributes == _EXPECTED_SERVICE
        assert client.calls == [
            (
                "http://169.254.169.254",
                ("project/project-id", "instance/id", "instance/region"),
            )
        ]

    def test_reports_a_function_as_a_service(self, root):
        env = {**_SERVICE_ENV, "FUNCTION_TARGET": "handler", "GAE_RUNTIME": "py312"}
        client = _FakeMetadataClient(_CLOUD_RUN_ANSWERS)
        assert detect_gcp(root({}), env, client) == _EXPECTED_SERVICE

    def test_reports_a_job(self, root):
        client = _FakeMetadataClient(_CLOUD_RUN_ANSWERS)

        attributes = detect_gcp(root(_GOOGLE_DMI), _JOB_ENV, client)

        assert attributes == {
            "cloud.provider": "gcp",
            "cloud.platform": "gcp_cloud_run",
            "cloud.account.id": _PROJECT,
            "cloud.region": "us-central1",
            "cloud.resource_id": (
                f"//run.googleapis.com/projects/{_PROJECT}/locations/us-central1"
                "/jobs/my-job"
            ),
            "faas.name": "my-job",
            "faas.instance": "0087244a80f4e1b8c7d2",
            "gcp.cloud_run.job.execution": "my-job-abcde",
            "gcp.cloud_run.job.task_index": 3,
        }

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            ("0", 0),
            (" 12 ", 12),
            ("-1", -1),
            ("1.5", None),
            ("x", None),
            ("", None),
            ("١", None),
            (str(2**63), None),
        ],
    )
    def test_reports_the_task_index_as_an_integer(self, root, value, expected):
        env = {**_JOB_ENV, "CLOUD_RUN_TASK_INDEX": value}
        attributes = detect_gcp(root({}), env, _FakeMetadataClient())
        assert attributes.get("gcp.cloud_run.job.task_index") == expected

    def test_keeps_what_the_environment_gave_when_the_client_fails(self, root):
        client = _FakeMetadataClient(error=TimeoutError())
        assert detect_gcp(root({}), _SERVICE_ENV, client) == {
            "cloud.provider": "gcp",
            "cloud.platform": "gcp_cloud_run",
            "faas.name": "my-service",
            "faas.version": "my-service-00001-abc",
        }

    def test_needs_the_region_for_the_resource_id(self, root):
        answers = dict(_CLOUD_RUN_ANSWERS)
        del answers["instance/region"]
        attributes = detect_gcp(root({}), _SERVICE_ENV, _FakeMetadataClient(answers))
        assert "cloud.region" not in attributes
        assert "cloud.resource_id" not in attributes
        assert attributes["cloud.account.id"] == _PROJECT


class TestNothingToDetect:
    @pytest.mark.parametrize(
        ("files", "env"),
        [
            ({}, {}),
            ({"sys/class/dmi/id/product_name": "Amazon EC2\n"}, {}),
            (_GOOGLE_DMI, {"KUBERNETES_SERVICE_HOST": "10.0.0.1"}),
            (_GOOGLE_DMI, {"GAE_SERVICE": "default"}),
            (_GOOGLE_DMI, {"FUNCTION_TARGET": "handler"}),
        ],
    )
    def test_adds_nothing_and_makes_no_call(self, root, files, env):
        client = _FakeMetadataClient(_COMPUTE_ENGINE_ANSWERS)
        assert detect_gcp(root(files), env, client) == {}
        assert client.calls == []


class _HttpServer(ThreadingHTTPServer):
    # The client opens one connection per path at once, more than the default
    # backlog of 5, and a dropped connection is retried only after a second.
    request_queue_size = 64


class _Server:
    """Answer every request with one fixed response."""

    def __init__(self, status, headers, body):
        self.request_headers = []
        server = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                server.request_headers.append(dict(self.headers))
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args):
                pass

        self._http = _HttpServer(("127.0.0.1", 0), Handler)
        self._thread = Thread(
            target=self._http.serve_forever, args=(0.01,), daemon=True
        )

    def __enter__(self):
        self._thread.start()
        return f"http://127.0.0.1:{self._http.server_address[1]}"

    def __exit__(self, *_exc):
        self._http.shutdown()
        self._http.server_close()


class TestHttpGcpMetadataClient:
    def test_sends_the_flavor_header_and_trims_the_body(self):
        server = _Server(200, {"Metadata-Flavor": "Google"}, b" my-project \n")
        with server as base_url:
            answers = HttpGcpMetadataClient(0.5).get(base_url, ["project/project-id"])
        assert answers == {"project/project-id": "my-project"}
        assert server.request_headers[0]["Metadata-Flavor"] == "Google"

    @pytest.mark.parametrize(
        ("status", "headers", "body"),
        [
            (200, {}, b"my-project"),
            (200, {"Metadata-Flavor": "Other"}, b"my-project"),
            (200, {"Metadata-Flavor": "Google"}, b"  \n"),
            (404, {"Metadata-Flavor": "Google"}, b"my-project"),
            (503, {"Metadata-Flavor": "Google"}, b"my-project"),
        ],
    )
    def test_ignores_answers_that_do_not_count(self, status, headers, body):
        with _Server(status, headers, body) as base_url:
            answers = HttpGcpMetadataClient(0.5).get(base_url, ["project/project-id"])
        assert answers == {}

    def test_returns_nothing_when_the_server_is_unreachable(self):
        assert HttpGcpMetadataClient(0.5).get("http://127.0.0.1:9", ["a", "b"]) == {}
