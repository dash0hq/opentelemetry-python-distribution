import os
from importlib.util import find_spec

import pytest
from dash0.opentelemetry import resource as resource_module
from dash0.opentelemetry._environment_variables import (
    DASH0_AUTOMATIC_SERVICE_NAME,
    OTEL_RESOURCE_ATTRIBUTES,
    OTEL_SERVICE_NAME,
)
from dash0.opentelemetry.resource import (
    Dash0DistributionResourceDetector,
    Dash0KubernetesResourceDetector,
    Dash0ServiceNameResourceDetector,
    apply_detected_resource_attributes,
    detect_fallback_service_name,
    detect_service_metadata,
    distribution_of_running_program,
    module_run_with_dash_m,
    pod_uid_from_cgroup_v1,
    pod_uid_from_cgroup_v2,
    running_in_kubernetes,
    service_metadata_from_pyproject,
)
from dash0.opentelemetry.version import __version__

_POD_UID = "2edc9ee8-c9a2-4f3e-9f5e-1a2b3c4d5e6f"

_needs_tomllib = pytest.mark.skipif(
    find_spec("tomllib") is None,
    reason="reading pyproject.toml needs tomllib, which arrived in 3.11",
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for variable in (
        OTEL_RESOURCE_ATTRIBUTES,
        OTEL_SERVICE_NAME,
        DASH0_AUTOMATIC_SERVICE_NAME,
    ):
        monkeypatch.delenv(variable, raising=False)
    # No Kubernetes by default, so detection stays inert unless a test opts in.
    monkeypatch.setattr(resource_module, "running_in_kubernetes", lambda: False)
    monkeypatch.setattr(resource_module, "distributions", list)
    monkeypatch.setattr(resource_module, "packages_distributions", dict)


def test_pod_uid_from_cgroup_v1(monkeypatch):
    line = f"1234 1234 0:42 / /var/lib/kubelet/pods/{_POD_UID}/etc-hosts rw"
    monkeypatch.setattr(
        resource_module, "_read_candidate_lines", lambda *a, **k: [line]
    )
    assert pod_uid_from_cgroup_v1() == _POD_UID


def test_pod_uid_from_cgroup_v2(monkeypatch):
    slice_uid = _POD_UID.replace("-", "_")
    line = (
        "0::/kubepods.slice/kubepods-besteffort.slice/"
        f"kubepods-besteffort-pod{slice_uid}.slice/"
        "cri-containerd-" + ("a" * 64) + ".scope"
    )
    monkeypatch.setattr(
        resource_module, "_read_candidate_lines", lambda *a, **k: [line]
    )
    assert pod_uid_from_cgroup_v2() == _POD_UID


def test_a_mountinfo_carrying_an_undecodable_byte_still_yields_the_pod_uid(
    monkeypatch, tmp_path
):
    mountinfo = tmp_path / "mountinfo"
    mountinfo.write_bytes(
        b"900 800 0:50 /mnt/"
        + (b"\xe9" * 60)
        + b" /data rw,relatime shared:1 ext4\n"
        + f"901 800 0:51 / /var/lib/kubelet/pods/{_POD_UID}/etc-hosts rw\n".encode()
    )
    monkeypatch.setattr(resource_module, "_CGROUP_V1_MOUNTINFO", str(mountinfo))

    assert pod_uid_from_cgroup_v1() == _POD_UID


def test_a_non_uuid_segment_under_pods_is_skipped(monkeypatch, tmp_path):
    mountinfo = tmp_path / "mountinfo"
    mountinfo.write_bytes(
        b"900 800 0:50 /srv/pods/"
        + (b"\xe9" * 40)
        + b" /data rw,relatime shared:1\n"
        + f"901 800 0:51 / /var/lib/kubelet/pods/{_POD_UID}/etc-hosts rw\n".encode()
    )
    monkeypatch.setattr(resource_module, "_CGROUP_V1_MOUNTINFO", str(mountinfo))

    assert pod_uid_from_cgroup_v1() == _POD_UID


def test_a_second_pods_marker_on_one_line_is_searched_too(monkeypatch):
    line = f"900 800 0:50 /srv/pods/{'x' * 40} /var/lib/kubelet/pods/{_POD_UID}/x rw"
    monkeypatch.setattr(
        resource_module, "_read_candidate_lines", lambda *a, **k: [line]
    )

    assert pod_uid_from_cgroup_v1() == _POD_UID


def test_a_pods_marker_overlapping_the_previous_one_is_searched_too(monkeypatch):
    line = f"111 222 0:1 /mnt/pods/pods/{_POD_UID}/x /y rw - ext4 /dev/x rw"
    monkeypatch.setattr(
        resource_module, "_read_candidate_lines", lambda *a, **k: [line]
    )

    assert pod_uid_from_cgroup_v1() == _POD_UID


def test_a_static_pod_uid_with_no_hyphens_is_detected(monkeypatch):
    static_uid = "d4a0cb0a1d5a11ea9d3642010a800175"
    line = f"2172 2135 259:1 /var/lib/kubelet/pods/{static_uid}/etc-hosts /etc/hosts rw"
    monkeypatch.setattr(
        resource_module, "_read_candidate_lines", lambda *a, **k: [line]
    )

    assert pod_uid_from_cgroup_v1() == static_uid


def test_a_static_pod_uid_with_no_hyphens_is_detected_from_a_cgroupfs_segment(
    monkeypatch,
):
    static_uid = "d4a0cb0a1d5a11ea9d3642010a800175"
    line = f"12:devices:/kubepods/besteffort/pod{static_uid}/" + ("a" * 64)
    monkeypatch.setattr(
        resource_module, "_read_candidate_lines", lambda *a, **k: [line]
    )

    assert pod_uid_from_cgroup_v2() == static_uid


def test_a_static_pod_uid_with_no_hyphens_is_detected_from_a_systemd_slice(monkeypatch):
    static_uid = "d4a0cb0a1d5a11ea9d3642010a800175"
    line = (
        "0::/kubepods.slice/kubepods-besteffort.slice/"
        f"kubepods-besteffort-pod{static_uid}.slice/"
        "cri-containerd-" + ("a" * 64) + ".scope"
    )
    monkeypatch.setattr(
        resource_module, "_read_candidate_lines", lambda *a, **k: [line]
    )

    assert pod_uid_from_cgroup_v2() == static_uid


def test_a_longer_hex_segment_under_pods_is_not_truncated_into_a_uuid(monkeypatch):
    line = f"111 222 0:1 / /var/lib/kubelet/pods/{_POD_UID}abcd/etc-hosts rw"
    monkeypatch.setattr(
        resource_module, "_read_candidate_lines", lambda *a, **k: [line]
    )

    assert pod_uid_from_cgroup_v1() is None


def test_a_non_uuid_cgroupfs_segment_is_never_reported_as_the_pod_uid(monkeypatch):
    line = "12:devices:/some/pod" + ("Z" * 36) + "/" + ("a" * 64)
    monkeypatch.setattr(
        resource_module, "_read_candidate_lines", lambda *a, **k: [line]
    )

    assert pod_uid_from_cgroup_v2() is None


def test_a_systemd_slice_holding_one_hex_character_too_many_is_not_a_pod_uid(
    monkeypatch,
):
    line = (
        "0::/kubepods.slice/kubepods-besteffort.slice/"
        "kubepods-besteffort-podd4a0cb0a1d5a11ea9d3642010a8001750.slice/"
        "cri-containerd-" + ("a" * 64) + ".scope"
    )
    monkeypatch.setattr(
        resource_module, "_read_candidate_lines", lambda *a, **k: [line]
    )

    assert pod_uid_from_cgroup_v2() is None


def test_an_etc_hosts_carrying_an_undecodable_byte_still_reports_kubernetes(
    monkeypatch, tmp_path
):
    hosts = tmp_path / "hosts"
    hosts.write_bytes(b"# Kubernetes-managed hosts file\n127.0.0.1\tcaf\xe9\n")
    monkeypatch.setattr(resource_module, "_ETC_HOSTS", str(hosts))

    assert running_in_kubernetes() is True


def test_detect_fallback_service_name(monkeypatch):
    monkeypatch.setattr(resource_module.sys, "argv", ["/opt/app/server.py"])
    assert detect_fallback_service_name() == "server"


def test_a_service_detection_failure_still_leaves_the_distro_attributes(monkeypatch):
    monkeypatch.setattr(
        resource_module, "detect_service_metadata", _raise_unicode_decode_error
    )
    monkeypatch.setattr(resource_module, "detect_kubernetes_pod_uid", lambda: _POD_UID)

    apply_detected_resource_attributes("9.9.9")

    attributes = os.environ[OTEL_RESOURCE_ATTRIBUTES]
    assert "telemetry.distro.name=dash0-python" in attributes
    assert "telemetry.distro.version=9.9.9" in attributes
    assert f"k8s.pod.uid={_POD_UID}" in attributes
    assert OTEL_SERVICE_NAME not in os.environ


def test_a_pod_uid_failure_still_leaves_the_distro_attributes(monkeypatch):
    monkeypatch.setattr(
        resource_module, "detect_kubernetes_pod_uid", _raise_unicode_decode_error
    )
    monkeypatch.setattr(resource_module.sys, "argv", ["/opt/app/server.py"])

    apply_detected_resource_attributes("9.9.9")

    attributes = os.environ[OTEL_RESOURCE_ATTRIBUTES]
    assert "telemetry.distro.name=dash0-python" in attributes
    assert "k8s.pod.uid" not in attributes
    assert os.environ[OTEL_SERVICE_NAME] == "server"


def test_apply_sets_distro_attributes_and_service_name(monkeypatch):
    monkeypatch.setattr(resource_module.sys, "argv", ["/opt/app/server.py"])

    apply_detected_resource_attributes("9.9.9")

    assert os.environ[OTEL_SERVICE_NAME] == "server"
    attributes = os.environ[OTEL_RESOURCE_ATTRIBUTES]
    assert "telemetry.distro.name=dash0-python" in attributes
    assert "telemetry.distro.version=9.9.9" in attributes


def test_apply_respects_existing_service_name(monkeypatch):
    monkeypatch.setattr(resource_module.sys, "argv", ["/opt/app/server.py"])
    monkeypatch.setenv(OTEL_SERVICE_NAME, "explicit")

    apply_detected_resource_attributes("9.9.9")

    assert os.environ[OTEL_SERVICE_NAME] == "explicit"


def test_apply_respects_service_name_opt_out(monkeypatch):
    monkeypatch.setattr(resource_module.sys, "argv", ["/opt/app/server.py"])
    monkeypatch.setenv(DASH0_AUTOMATIC_SERVICE_NAME, "false")

    apply_detected_resource_attributes("9.9.9")

    assert OTEL_SERVICE_NAME not in os.environ


def test_merge_does_not_override_existing_attribute(monkeypatch):
    monkeypatch.setenv(OTEL_RESOURCE_ATTRIBUTES, "telemetry.distro.name=custom")
    monkeypatch.setattr(resource_module.sys, "argv", ["server.py"])

    apply_detected_resource_attributes("9.9.9")

    attributes = os.environ[OTEL_RESOURCE_ATTRIBUTES]
    assert "telemetry.distro.name=custom" in attributes
    assert "telemetry.distro.name=dash0-python" not in attributes


def test_distribution_detector_reports_distro_attributes():
    attributes = Dash0DistributionResourceDetector().detect().attributes

    assert attributes["telemetry.distro.name"] == "dash0-python"
    assert attributes["telemetry.distro.version"] == __version__


def test_kubernetes_detector_reports_pod_uid(monkeypatch):
    monkeypatch.setattr(resource_module, "detect_kubernetes_pod_uid", lambda: _POD_UID)

    attributes = Dash0KubernetesResourceDetector().detect().attributes

    assert attributes["k8s.pod.uid"] == _POD_UID


def test_kubernetes_detector_is_empty_outside_kubernetes():
    assert not Dash0KubernetesResourceDetector().detect().attributes


def _raise_unicode_decode_error(*_args, **_kwargs):
    raise UnicodeDecodeError("utf-8", b"\xe9", 0, 1, "invalid continuation byte")


def test_the_kubernetes_detector_reports_nothing_when_detection_raises(monkeypatch):
    monkeypatch.setattr(
        resource_module, "detect_kubernetes_pod_uid", _raise_unicode_decode_error
    )

    assert not Dash0KubernetesResourceDetector().detect().attributes


def test_the_service_name_detector_keeps_the_instance_id_when_detection_raises(
    monkeypatch,
):
    monkeypatch.setattr(
        resource_module, "_detected_service_metadata", _raise_unicode_decode_error
    )

    attributes = Dash0ServiceNameResourceDetector().detect().attributes

    assert attributes["service.instance.id"]
    assert "service.name" not in attributes


def test_service_name_detector_reports_fallback_service_name(monkeypatch):
    monkeypatch.setattr(resource_module.sys, "argv", ["/opt/app/server.py"])

    attributes = Dash0ServiceNameResourceDetector().detect().attributes

    assert attributes["service.name"] == "server"


def test_service_name_detector_wraps_upstream_instance_id(monkeypatch):
    monkeypatch.setattr(resource_module.sys, "argv", ["/opt/app/server.py"])

    attributes = Dash0ServiceNameResourceDetector().detect().attributes

    # Mirrors the upstream declarative `service` detector, which reports a
    # process-stable service.instance.id alongside the service name.
    assert attributes["service.instance.id"]


def test_service_name_detector_prefers_otel_service_name(monkeypatch):
    monkeypatch.setattr(resource_module.sys, "argv", ["/opt/app/server.py"])
    monkeypatch.setenv(OTEL_SERVICE_NAME, "explicit")

    attributes = Dash0ServiceNameResourceDetector().detect().attributes

    assert attributes["service.name"] == "explicit"


def test_service_name_detector_respects_opt_out(monkeypatch):
    monkeypatch.setattr(resource_module.sys, "argv", ["/opt/app/server.py"])
    monkeypatch.setenv(DASH0_AUTOMATIC_SERVICE_NAME, "false")

    attributes = Dash0ServiceNameResourceDetector().detect().attributes

    assert "service.name" not in attributes


def test_service_name_detector_suppresses_fallback_for_resource_attributes(
    monkeypatch,
):
    monkeypatch.setattr(resource_module.sys, "argv", ["/opt/app/server.py"])
    monkeypatch.setenv(OTEL_RESOURCE_ATTRIBUTES, "service.name=elsewhere")

    attributes = Dash0ServiceNameResourceDetector().detect().attributes

    # Declarative configuration ignores OTEL_RESOURCE_ATTRIBUTES by design, so
    # the detector neither resurrects the value nor papers over it with the
    # entrypoint fallback.
    assert "service.name" not in attributes


class _FakeEntryPoint:
    def __init__(self, group, name):
        self.group = group
        self.name = name


class _FakeDistribution:
    def __init__(self, name, version, scripts=()):
        self.metadata = {"Name": name, "Version": version}
        self.entry_points = [
            _FakeEntryPoint("console_scripts", script) for script in scripts
        ]


def test_a_console_script_names_the_distribution_that_declared_it(monkeypatch):
    monkeypatch.setattr(resource_module.sys, "argv", ["/usr/local/bin/checkout"])
    monkeypatch.setattr(
        resource_module,
        "distributions",
        lambda: [_FakeDistribution("checkout-service", "2.4.0", ("checkout",))],
    )
    monkeypatch.setattr(
        resource_module, "service_metadata_from_pyproject", lambda: (None, None)
    )

    assert detect_service_metadata() == ("checkout-service", "2.4.0")


def test_a_script_run_directly_claims_no_distribution(monkeypatch):
    """A path ending in .py is not a console script, so the scan is skipped."""
    monkeypatch.setattr(resource_module.sys, "argv", ["/opt/app/server.py"])
    monkeypatch.setattr(
        resource_module,
        "distributions",
        lambda: [_FakeDistribution("server", "1.0.0", ("server",))],
    )
    monkeypatch.setattr(resource_module, "packages_distributions", dict)

    assert distribution_of_running_program() is None


_PYTHON = "/usr/local/bin/python3.13"

_DASH_M_COMMAND_LINES = [
    ([_PYTHON, "-m", "checkout"], ["-m"]),
    ([_PYTHON, "-m", "checkout", "alpha", "beta"], ["-m", "alpha", "beta"]),
    ([_PYTHON, "-u", "-m", "checkout", "alpha"], ["-m", "alpha"]),
    ([_PYTHON, "-um", "checkout", "alpha"], ["-m", "alpha"]),
    ([_PYTHON, "-W", "ignore", "-m", "checkout"], ["-m"]),
    ([_PYTHON, "-X", "importtime", "-m", "checkout", "alpha"], ["-m", "alpha"]),
    (
        [_PYTHON, "-B", "-W", "ignore", "-X", "utf8", "-m", "checkout", "a", "b"],
        ["-m", "a", "b"],
    ),
]


@pytest.mark.parametrize("orig_argv, argv", _DASH_M_COMMAND_LINES)
def test_the_module_survives_every_spelling_of_dash_m(monkeypatch, orig_argv, argv):
    """Each pair is what a real interpreter reports at ``sitecustomize`` time.

    The flags are never parsed, so a cluster such as ``-um`` and an option
    carrying a value such as ``-W ignore`` both have to land on the module.
    """
    monkeypatch.setattr(resource_module.sys, "orig_argv", orig_argv)
    monkeypatch.setattr(resource_module.sys, "argv", argv)

    assert module_run_with_dash_m() == "checkout"


def test_a_command_line_without_dash_m_yields_no_module(monkeypatch):
    monkeypatch.setattr(resource_module.sys, "orig_argv", [_PYTHON, "/opt/app/app.py"])
    monkeypatch.setattr(resource_module.sys, "argv", ["/opt/app/app.py"])

    assert module_run_with_dash_m() is None


def test_python_dash_m_names_the_distribution_that_installed_the_package(monkeypatch):
    """``__main__`` does not exist yet, so the module comes from ``orig_argv``."""
    monkeypatch.setattr(
        resource_module.sys, "orig_argv", [_PYTHON, "-m", "checkout.cli"]
    )
    monkeypatch.setattr(resource_module.sys, "argv", ["-m"])
    monkeypatch.setattr(
        resource_module,
        "packages_distributions",
        lambda: {"checkout": ["checkout-service"]},
    )
    monkeypatch.setattr(
        resource_module,
        "distributions",
        lambda: [_FakeDistribution("checkout_service", "3.1.0")],
    )

    assert detect_service_metadata() == ("checkout_service", "3.1.0")


def test_python_dash_m_never_reports_the_flag_as_the_service_name(monkeypatch):
    """The regression: ``path.basename("-m")`` used to become the service name."""
    monkeypatch.setattr(resource_module.sys, "orig_argv", [_PYTHON, "-m", "checkout"])
    monkeypatch.setattr(resource_module.sys, "argv", ["-m"])

    assert detect_fallback_service_name() == "checkout"


def test_an_unresolvable_dash_m_reports_no_service_name(monkeypatch):
    """Without ``orig_argv`` there is no module to name, and ``-m`` is not one."""
    monkeypatch.setattr(resource_module.sys, "orig_argv", [])
    monkeypatch.setattr(resource_module.sys, "argv", ["-m"])

    assert detect_fallback_service_name() is None


def test_a_generic_runner_claims_no_distribution(monkeypatch):
    """``gunicorn`` declares a console script, but it launches someone else."""
    monkeypatch.setattr(resource_module.sys, "argv", ["/usr/local/bin/gunicorn"])
    monkeypatch.setattr(
        resource_module,
        "distributions",
        lambda: [_FakeDistribution("gunicorn", "23.0.0", ("gunicorn",))],
    )

    assert distribution_of_running_program() is None


def test_a_generic_runner_supplies_no_fallback_name(monkeypatch):
    monkeypatch.setattr(resource_module.sys, "argv", ["/usr/local/bin/gunicorn"])

    assert detect_fallback_service_name() is None


def test_a_generic_runner_run_as_a_module_claims_no_distribution(monkeypatch):
    """``python -m uvicorn`` reached the runner's own distribution metadata."""
    monkeypatch.setattr(
        resource_module.sys, "orig_argv", [_PYTHON, "-m", "uvicorn", "--version"]
    )
    monkeypatch.setattr(resource_module.sys, "argv", ["-m", "--version"])
    monkeypatch.setattr(
        resource_module, "packages_distributions", lambda: {"uvicorn": ["uvicorn"]}
    )
    monkeypatch.setattr(
        resource_module,
        "distributions",
        lambda: [_FakeDistribution("uvicorn", "0.54.0")],
    )

    assert distribution_of_running_program() is None


@pytest.mark.parametrize(
    "module", ["gunicorn", "celery", "flask", "flask.cli", "celery.__main__"]
)
def test_a_generic_runner_run_as_a_module_supplies_no_fallback_name(
    monkeypatch, module
):
    """The check is against the top-level package, so a submodule cannot slip by."""
    monkeypatch.setattr(resource_module.sys, "orig_argv", [_PYTHON, "-m", module])
    monkeypatch.setattr(resource_module.sys, "argv", ["-m"])

    assert detect_fallback_service_name() is None


_LAUNCHERS_ADDED_FOR_ISSUE_138 = [
    "airflow",
    "apache-airflow",
    "chalice",
    "dagster",
    "fastapi",
    "prefect",
    "pserve",
    "scrapy",
    "streamlit",
    "twistd",
    "uwsgi",
]


@pytest.mark.parametrize("launcher", _LAUNCHERS_ADDED_FOR_ISSUE_138)
def test_a_launcher_console_script_supplies_no_fallback_name(monkeypatch, launcher):
    monkeypatch.setattr(resource_module.sys, "argv", [f"/usr/local/bin/{launcher}"])

    assert detect_fallback_service_name() is None


@pytest.mark.parametrize(
    "launcher", ["airflow", "chalice", "dagster", "fastapi", "prefect", "streamlit"]
)
def test_a_launcher_run_as_a_module_supplies_no_fallback_name(monkeypatch, launcher):
    monkeypatch.setattr(resource_module.sys, "orig_argv", [_PYTHON, "-m", launcher])
    monkeypatch.setattr(resource_module.sys, "argv", ["-m"])

    assert detect_fallback_service_name() is None


def test_uwsgi_is_recognized_from_the_bare_name_it_puts_in_argv(monkeypatch):
    """uWSGI sets ``sys.argv[0]`` to the literal ``uwsgi``, with no directory."""
    monkeypatch.setattr(resource_module.sys, "argv", ["uwsgi"])

    assert detect_fallback_service_name() is None
    assert distribution_of_running_program() is None


@_needs_tomllib
def test_fastapi_run_names_the_application_and_not_fastapi(monkeypatch, tmp_path):
    """``fastapi run main.py`` named the service after FastAPI's own release."""
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "checkout-service"\nversion = "2.4.0"\n', encoding="utf8"
    )
    binaries = tmp_path / ".venv" / "bin"
    binaries.mkdir(parents=True)
    monkeypatch.setattr(
        resource_module.sys, "argv", [str(binaries / "fastapi"), "run", "main.py"]
    )
    monkeypatch.setattr(
        resource_module,
        "distributions",
        lambda: [_FakeDistribution("fastapi", "0.115.0", ("fastapi",))],
    )

    assert detect_service_metadata() == ("checkout-service", "2.4.0")


def test_a_module_that_is_not_a_runner_still_names_itself(monkeypatch):
    monkeypatch.setattr(resource_module.sys, "orig_argv", [_PYTHON, "-m", "checkout"])
    monkeypatch.setattr(resource_module.sys, "argv", ["-m"])

    assert detect_fallback_service_name() == "checkout"


def test_a_django_manage_script_supplies_no_fallback_name(monkeypatch):
    """The ``.py`` suffix comes off before the runner check, or it never matches."""
    monkeypatch.setattr(resource_module.sys, "argv", ["/app/manage.py"])

    assert detect_fallback_service_name() is None


@pytest.mark.parametrize("script", ["uvicorn.exe", "gunicorn.exe", "fastapi.exe"])
def test_a_runner_installed_as_a_windows_executable_supplies_no_fallback_name(
    monkeypatch, script
):
    """``uvicorn.exe`` used to become the service name, defeating the list."""
    monkeypatch.setattr(resource_module.sys, "argv", [f"/opt/venv/Scripts/{script}"])

    assert detect_fallback_service_name() is None


def test_a_windows_console_script_still_names_the_distribution(monkeypatch):
    """The entry point is declared as ``checkout``, so ``.exe`` has to come off."""
    monkeypatch.setattr(resource_module.sys, "argv", ["/opt/venv/Scripts/checkout.exe"])
    monkeypatch.setattr(
        resource_module,
        "distributions",
        lambda: [_FakeDistribution("checkout-service", "2.4.0", ("checkout",))],
    )

    assert detect_service_metadata() == ("checkout-service", "2.4.0")


def test_a_windowed_source_script_keeps_its_name_and_claims_no_distribution(
    monkeypatch,
):
    monkeypatch.setattr(resource_module.sys, "argv", ["/opt/app/server.pyw"])
    monkeypatch.setattr(
        resource_module,
        "distributions",
        lambda: [_FakeDistribution("server", "1.0.0", ("server",))],
    )

    assert detect_fallback_service_name() == "server"
    assert distribution_of_running_program() is None


def test_a_generic_runner_leaves_the_service_name_unset(monkeypatch):
    """Nothing identifies the service, so ``unknown_service`` has to stand."""
    monkeypatch.setattr(resource_module.sys, "argv", ["/usr/local/bin/gunicorn"])
    monkeypatch.setattr(
        resource_module,
        "distributions",
        lambda: [_FakeDistribution("gunicorn", "23.0.0", ("gunicorn",))],
    )
    monkeypatch.setattr(
        resource_module, "service_metadata_from_pyproject", lambda: (None, None)
    )

    assert detect_service_metadata() == (None, None)

    apply_detected_resource_attributes("9.9.9")

    assert OTEL_SERVICE_NAME not in os.environ
    assert "service.version" not in os.environ.get(OTEL_RESOURCE_ATTRIBUTES, "")


@_needs_tomllib
def test_pyproject_supplies_the_name_when_nothing_is_installed(monkeypatch, tmp_path):
    source = tmp_path / "src"
    source.mkdir()
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "checkout-service"\nversion = "0.9.1"\n', encoding="utf8"
    )
    monkeypatch.setattr(resource_module.sys, "argv", [str(source / "app.py")])
    monkeypatch.setattr(resource_module, "distributions", list)
    monkeypatch.setattr(resource_module, "packages_distributions", dict)

    assert service_metadata_from_pyproject() == ("checkout-service", "0.9.1")
    assert detect_service_metadata() == ("checkout-service", "0.9.1")


@_needs_tomllib
def test_a_console_script_naming_another_project_loses_to_pyproject(
    monkeypatch, tmp_path
):
    """``circus`` declares ``circusd``, so the two names disagree on the service."""
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "checkout-service"\nversion = "2.4.0"\n', encoding="utf8"
    )
    binaries = tmp_path / ".venv" / "bin"
    binaries.mkdir(parents=True)
    monkeypatch.setattr(resource_module.sys, "argv", [str(binaries / "circusd")])
    monkeypatch.setattr(
        resource_module,
        "distributions",
        lambda: [_FakeDistribution("circus", "0.19.0", ("circusd",))],
    )

    assert detect_service_metadata() == ("checkout-service", "2.4.0")


def test_a_console_script_naming_another_project_stands_without_a_pyproject(
    monkeypatch,
):
    """A deployed container ships no manifest, so a name beats no name at all."""
    monkeypatch.setattr(resource_module.sys, "argv", ["/usr/local/bin/circusd"])
    monkeypatch.setattr(
        resource_module,
        "distributions",
        lambda: [_FakeDistribution("circus", "0.19.0", ("circusd",))],
    )
    monkeypatch.setattr(
        resource_module, "service_metadata_from_pyproject", lambda: (None, None)
    )

    assert detect_service_metadata() == ("circus", "0.19.0")


@_needs_tomllib
def test_a_console_script_matching_its_distribution_outranks_pyproject(
    monkeypatch, tmp_path
):
    """Agreeing names describe the application itself, which the install dates."""
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "checkout"\nversion = "9.9.9.dev0"\n', encoding="utf8"
    )
    binaries = tmp_path / ".venv" / "bin"
    binaries.mkdir(parents=True)
    monkeypatch.setattr(resource_module.sys, "argv", [str(binaries / "checkout")])
    monkeypatch.setattr(
        resource_module,
        "distributions",
        lambda: [_FakeDistribution("checkout", "2.4.0", ("checkout",))],
    )

    assert detect_service_metadata() == ("checkout", "2.4.0")


def test_a_module_run_with_dash_m_never_loses_to_pyproject(monkeypatch):
    """A package name routinely differs from its distribution name."""
    monkeypatch.setattr(resource_module.sys, "orig_argv", [_PYTHON, "-m", "checkout"])
    monkeypatch.setattr(resource_module.sys, "argv", ["-m"])
    monkeypatch.setattr(
        resource_module,
        "packages_distributions",
        lambda: {"checkout": ["checkout-service"]},
    )
    monkeypatch.setattr(
        resource_module,
        "distributions",
        lambda: [_FakeDistribution("checkout-service", "3.1.0")],
    )
    monkeypatch.setattr(
        resource_module, "service_metadata_from_pyproject", lambda: ("elsewhere", "0.1")
    )

    assert detect_service_metadata() == ("checkout-service", "3.1.0")


@_needs_tomllib
def test_the_walk_up_stops_at_a_git_directory(monkeypatch, tmp_path):
    """A monorepo must not hand the entrypoint the root project's name."""
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "the-monorepo"\n', encoding="utf8"
    )
    inner = tmp_path / "services" / "checkout"
    inner.mkdir(parents=True)
    (inner / ".git").mkdir()
    monkeypatch.setattr(resource_module.sys, "argv", [str(inner / "app.py")])

    assert service_metadata_from_pyproject() == (None, None)


@_needs_tomllib
def test_a_pyproject_without_a_project_table_is_ignored(monkeypatch, tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        "[tool.ruff]\nline-length = 88\n", encoding="utf8"
    )
    monkeypatch.setattr(resource_module.sys, "argv", [str(tmp_path / "app.py")])
    monkeypatch.setattr(resource_module, "distributions", list)
    monkeypatch.setattr(resource_module, "packages_distributions", dict)

    assert service_metadata_from_pyproject() == (None, None)
    assert detect_service_metadata() == ("app", None)


def test_a_version_is_never_invented(monkeypatch):
    """Absent is better than wrong, so the entrypoint fallback carries none."""
    monkeypatch.setattr(resource_module.sys, "argv", ["/opt/app/server.py"])
    monkeypatch.setattr(resource_module, "distributions", list)
    monkeypatch.setattr(resource_module, "packages_distributions", dict)

    assert detect_service_metadata() == ("server", None)


def test_apply_reports_the_detected_service_version(monkeypatch):
    monkeypatch.setattr(resource_module.sys, "argv", ["/usr/local/bin/checkout"])
    monkeypatch.setattr(
        resource_module,
        "distributions",
        lambda: [_FakeDistribution("checkout-service", "2.4.0", ("checkout",))],
    )

    apply_detected_resource_attributes("9.9.9")

    assert os.environ[OTEL_SERVICE_NAME] == "checkout-service"
    assert "service.version=2.4.0" in os.environ[OTEL_RESOURCE_ATTRIBUTES]


def test_an_explicit_service_name_suppresses_detection_entirely(monkeypatch):
    monkeypatch.setattr(resource_module.sys, "argv", ["/usr/local/bin/checkout"])
    monkeypatch.setattr(
        resource_module,
        "distributions",
        lambda: [_FakeDistribution("checkout-service", "2.4.0", ("checkout",))],
    )
    monkeypatch.setenv(OTEL_SERVICE_NAME, "explicit")

    apply_detected_resource_attributes("9.9.9")

    assert os.environ[OTEL_SERVICE_NAME] == "explicit"
    assert "service.version" not in os.environ[OTEL_RESOURCE_ATTRIBUTES]


def test_the_declarative_detector_reports_name_and_version(monkeypatch):
    monkeypatch.setattr(resource_module.sys, "argv", ["/usr/local/bin/checkout"])
    monkeypatch.setattr(
        resource_module,
        "distributions",
        lambda: [_FakeDistribution("checkout-service", "2.4.0", ("checkout",))],
    )

    attributes = Dash0ServiceNameResourceDetector().detect().attributes

    assert attributes["service.name"] == "checkout-service"
    assert attributes["service.version"] == "2.4.0"
    assert attributes["service.instance.id"]
