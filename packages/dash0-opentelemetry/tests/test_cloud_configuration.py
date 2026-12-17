"""Where the cloud detectors run, what they replace upstream, and the opt-outs.

The detection itself is replaced with fixed attributes here, because these
tests are about placement and precedence. ``test_aws_detection.py``,
``test_gcp_detection.py`` and the fixture tests cover what they detect.
"""

import logging
from dataclasses import fields
from json import loads
from pathlib import Path
from subprocess import run
from sys import executable

import pytest
from dash0.opentelemetry import cloud_configuration
from dash0.opentelemetry import resource as resource_module
from dash0.opentelemetry._environment_variables import (
    DASH0_AWS_RESOURCE_DETECTION,
    DASH0_GCP_RESOURCE_DETECTION,
    OTEL_RESOURCE_ATTRIBUTES,
    OTEL_SERVICE_NAME,
)
from dash0.opentelemetry.cloud_configuration import (
    _UNCHANGED,
    cloud_detectors_in_environment,
    drop_replaced_upstream_detectors_from_environment,
    environment_resource_detectors,
    file_with_cloud_detectors,
    user_detectors_restored,
)
from dash0.opentelemetry.resource import (
    Dash0AwsResourceDetector,
    Dash0GcpResourceDetector,
)
from opentelemetry._configuration._resource import create_resource
from opentelemetry.configuration import load_config_file
from opentelemetry.sdk.environment_variables import (
    OTEL_EXPERIMENTAL_RESOURCE_DETECTORS,
)
from opentelemetry.sdk.resources import Resource

DASH0_AWS = "dash0_aws"
DASH0_GCP = "dash0_gcp"

_GCP_FIXTURES = Path(__file__).parent / "fixtures" / "gcp"

# Read by the real GCP platform check, which some tests below run.
_GCP_PLATFORM_VARIABLES = (
    "KUBERNETES_SERVICE_HOST",
    "FUNCTION_TARGET",
    "K_SERVICE",
    "K_REVISION",
    "K_CONFIGURATION",
    "GAE_SERVICE",
    "CLOUD_RUN_WORKER_POOL",
    "CLOUD_RUN_INSTANCE",
    "CLOUD_RUN_JOB",
    "CLOUD_RUN_EXECUTION",
    "CLOUD_RUN_TASK_INDEX",
    "GCE_METADATA_HOST",
)

_REAL_PLATFORM_IS_KNOWN = cloud_configuration._platform_is_known

_AWS_ATTRIBUTES = {
    "cloud.provider": "aws",
    "cloud.platform": "aws_ec2",
    "host.id": "i-0123456789abcdef0",
    "host.name": "ip-192-0-2-10.us-west-2.compute.internal",
    "container.image.tags": ["2023"],
}

_GCP_ATTRIBUTES = {
    "cloud.provider": "gcp",
    "cloud.platform": "gcp_compute_engine",
    "cloud.account.id": "example-project",
    "host.id": "1234567890123456001",
    "host.name": "example-vm",
}


def _on_aws(detector):
    return detector.name == DASH0_AWS


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch, tmp_path):
    for variable in (
        DASH0_AWS_RESOURCE_DETECTION,
        DASH0_GCP_RESOURCE_DETECTION,
        OTEL_EXPERIMENTAL_RESOURCE_DETECTORS,
        OTEL_RESOURCE_ATTRIBUTES,
        OTEL_SERVICE_NAME,
        *_GCP_PLATFORM_VARIABLES,
    ):
        monkeypatch.setenv(variable, "")
        monkeypatch.delenv(variable)
    monkeypatch.setattr(cloud_configuration, "_platform_is_known", _on_aws)
    monkeypatch.setattr(cloud_configuration, "_user_detectors", _UNCHANGED)
    monkeypatch.setattr(
        cloud_configuration, "_registered_detector_names", lambda: set()
    )
    monkeypatch.setattr(cloud_configuration, "_ROOT", str(tmp_path))
    monkeypatch.setattr(
        resource_module, "detect_aws", lambda *_args: dict(_AWS_ATTRIBUTES)
    )
    monkeypatch.setattr(
        resource_module, "detect_gcp", lambda *_args: dict(_GCP_ATTRIBUTES)
    )


def _warnings(caplog):
    return [
        record.getMessage()
        for record in caplog.records
        if record.levelno == logging.WARNING
    ]


class TestEnvironmentResourceDetectors:
    @pytest.mark.parametrize(
        ("configured", "expected"),
        [
            ("", "dash0_aws"),
            ("host,os", "host,os,dash0_aws"),
            (" host , process ", "host,process,dash0_aws"),
            ("host,otel,process", "host,dash0_aws,otel,process"),
            ("dash0_aws,host", "host,dash0_aws"),
            ("host,dash0_aws,dash0_aws", "host,dash0_aws"),
            ("*", "*,dash0_aws"),
        ],
    )
    def test_places_dash0_aws_last_or_before_otel(self, configured, expected):
        assert environment_resource_detectors(configured, [DASH0_AWS]) == expected

    def test_leaves_a_list_that_already_ends_with_dash0_aws(self):
        assert environment_resource_detectors("host,dash0_aws", [DASH0_AWS]) is None

    def test_adds_nothing_where_local_state_shows_no_aws_platform(self):
        assert environment_resource_detectors("", []) is None
        assert environment_resource_detectors("host", []) is None
        assert environment_resource_detectors("dash0_aws,host", []) == "host"

    def test_replaces_the_upstream_ec2_ecs_and_eks_detectors(self, caplog):
        configured = "aws_ec2,host,aws_ecs,aws_eks,aws_lambda,aws_elastic_beanstalk"

        result = environment_resource_detectors(configured, [DASH0_AWS])

        assert result == "host,aws_lambda,aws_elastic_beanstalk,dash0_aws"
        assert _warnings(caplog) == [
            f"dash0: OTEL_EXPERIMENTAL_RESOURCE_DETECTORS names the upstream {name}"
            " resource detector; using dash0_aws in its place. Set"
            " DASH0_AWS_RESOURCE_DETECTION=false to keep it."
            for name in ("aws_ec2", "aws_ecs", "aws_eks")
        ]

    def test_replaces_the_upstream_detectors_off_aws_too(self, caplog):
        assert environment_resource_detectors("aws_ec2", []) == ""
        assert len(_warnings(caplog)) == 1

    def test_expands_the_wildcard_without_the_replaced_detectors(
        self, monkeypatch, caplog
    ):
        monkeypatch.setattr(
            cloud_configuration,
            "_registered_detector_names",
            lambda: {
                "otel",
                "service_instance",
                "host",
                "process",
                "dash0_aws",
                "aws_ec2",
                "aws_eks",
                "aws_lambda",
            },
        )

        result = environment_resource_detectors("process,*", [DASH0_AWS])

        assert result == "process,aws_lambda,host,dash0_aws"
        warnings = _warnings(caplog)
        assert len(warnings) == 2
        assert "upstream aws_ec2 resource detector" in warnings[0]
        assert "upstream aws_eks resource detector" in warnings[1]

    def test_leaves_everything_as_configured_when_turned_off(self, monkeypatch, caplog):
        monkeypatch.setenv(DASH0_AWS_RESOURCE_DETECTION, "FALSE")

        assert (
            environment_resource_detectors("aws_ec2,aws_eks,host", [DASH0_AWS]) is None
        )
        assert environment_resource_detectors("", [DASH0_AWS]) is None
        assert _warnings(caplog) == []

    def test_drops_a_named_dash0_aws_when_turned_off(self, monkeypatch, caplog):
        monkeypatch.setenv(DASH0_AWS_RESOURCE_DETECTION, "false")

        assert environment_resource_detectors("host,dash0_aws", [DASH0_AWS]) == "host"
        assert _warnings(caplog) == [
            "dash0: OTEL_EXPERIMENTAL_RESOURCE_DETECTORS names dash0_aws, but"
            " DASH0_AWS_RESOURCE_DETECTION=false turns it off."
        ]

    @pytest.mark.parametrize("value", ["true", "", "no", "0"])
    def test_stays_on_for_any_value_but_false(self, monkeypatch, value):
        monkeypatch.setenv(DASH0_AWS_RESOURCE_DETECTION, value)
        assert environment_resource_detectors("", [DASH0_AWS]) == "dash0_aws"


class TestCloudDetectorsInEnvironment:
    def test_sets_the_variable_inside_the_block_and_unsets_it_after(self, monkeypatch):
        from os import environ

        with cloud_detectors_in_environment():
            assert environ[OTEL_EXPERIMENTAL_RESOURCE_DETECTORS] == "dash0_aws"
        assert OTEL_EXPERIMENTAL_RESOURCE_DETECTORS not in environ

    def test_restores_a_value_the_user_set(self, monkeypatch):
        from os import environ

        monkeypatch.setenv(OTEL_EXPERIMENTAL_RESOURCE_DETECTORS, "aws_ec2,host")
        with cloud_detectors_in_environment():
            assert environ[OTEL_EXPERIMENTAL_RESOURCE_DETECTORS] == "host,dash0_aws"
        assert environ[OTEL_EXPERIMENTAL_RESOURCE_DETECTORS] == "aws_ec2,host"

    def test_leaves_the_variable_alone_off_aws(self, monkeypatch):
        from os import environ

        monkeypatch.setattr(
            cloud_configuration, "_platform_is_known", lambda _detector: False
        )
        with cloud_detectors_in_environment():
            assert OTEL_EXPERIMENTAL_RESOURCE_DETECTORS not in environ

    def test_leaves_the_variable_alone_when_turned_off(self, monkeypatch):
        """The ``opt-out`` fixture: a Nitro host with the variable set to ``false``."""
        from os import environ

        monkeypatch.setenv(DASH0_AWS_RESOURCE_DETECTION, "false")

        def platform_is_known(detector):
            if detector.name == DASH0_AWS:
                pytest.fail("checked the platform while turned off")
            return False

        monkeypatch.setattr(
            cloud_configuration, "_platform_is_known", platform_is_known
        )
        with cloud_detectors_in_environment():
            assert OTEL_EXPERIMENTAL_RESOURCE_DETECTORS not in environ

    def test_never_fails_the_block(self, monkeypatch):
        def fail(_detector):
            raise OSError("unreadable")

        monkeypatch.setattr(cloud_configuration, "_platform_is_known", fail)
        with cloud_detectors_in_environment():
            pass


class TestDropReplacedUpstreamDetectorsFromEnvironment:
    def test_drops_them_until_the_configurator_restores_the_value(
        self, monkeypatch, caplog
    ):
        from os import environ

        monkeypatch.setenv(OTEL_EXPERIMENTAL_RESOURCE_DETECTORS, "aws_ec2,host")

        drop_replaced_upstream_detectors_from_environment()
        assert environ[OTEL_EXPERIMENTAL_RESOURCE_DETECTORS] == "host"
        with cloud_detectors_in_environment():
            assert environ[OTEL_EXPERIMENTAL_RESOURCE_DETECTORS] == "host,dash0_aws"
        assert environ[OTEL_EXPERIMENTAL_RESOURCE_DETECTORS] == "aws_ec2,host"
        assert len(_warnings(caplog)) == 1

    def test_drops_a_named_dash0_aws_until_the_configurator_runs(self, monkeypatch):
        from os import environ

        monkeypatch.setenv(OTEL_EXPERIMENTAL_RESOURCE_DETECTORS, "dash0_aws")

        drop_replaced_upstream_detectors_from_environment()
        assert environ[OTEL_EXPERIMENTAL_RESOURCE_DETECTORS] == ""
        with cloud_detectors_in_environment():
            assert environ[OTEL_EXPERIMENTAL_RESOURCE_DETECTORS] == "dash0_aws"
        assert environ[OTEL_EXPERIMENTAL_RESOURCE_DETECTORS] == "dash0_aws"

    def test_comes_back_after_a_configuration_file_too(self, monkeypatch):
        from os import environ

        monkeypatch.setenv(OTEL_EXPERIMENTAL_RESOURCE_DETECTORS, "aws_eks")

        drop_replaced_upstream_detectors_from_environment()
        with user_detectors_restored():
            assert environ[OTEL_EXPERIMENTAL_RESOURCE_DETECTORS] == ""
        assert environ[OTEL_EXPERIMENTAL_RESOURCE_DETECTORS] == "aws_eks"

    def test_leaves_an_unset_variable_unset(self, monkeypatch):
        from os import environ

        drop_replaced_upstream_detectors_from_environment()
        assert OTEL_EXPERIMENTAL_RESOURCE_DETECTORS not in environ

    def test_importing_the_distro_leaves_the_sdk_logs_module_unimported(self):
        """The SDK's logs module builds a Resource from the variable at import
        time, so the distro has to run before it is imported."""
        code = (
            "import sys, dash0.opentelemetry.distro\n"
            "assert 'opentelemetry.sdk._logs' not in sys.modules\n"
            "assert 'opentelemetry.sdk.logs' not in sys.modules\n"
        )
        run([executable, "-c", code], check=True)


class TestPrecedenceOnTheEnvironmentPath:
    def test_runs_after_the_generic_detectors(self, monkeypatch):
        monkeypatch.setenv(OTEL_EXPERIMENTAL_RESOURCE_DETECTORS, "host")
        with cloud_detectors_in_environment():
            attributes = Resource.create().attributes

        assert attributes["host.name"] == _AWS_ATTRIBUTES["host.name"]
        assert attributes["host.id"] == _AWS_ATTRIBUTES["host.id"]
        assert attributes["cloud.platform"] == "aws_ec2"
        assert attributes["container.image.tags"] == ("2023",)

    def test_otel_resource_attributes_win(self, monkeypatch):
        monkeypatch.setenv(OTEL_EXPERIMENTAL_RESOURCE_DETECTORS, "host")
        monkeypatch.setenv(
            OTEL_RESOURCE_ATTRIBUTES, "host.id=mine,cloud.platform=aws_ecs"
        )
        with cloud_detectors_in_environment():
            attributes = Resource.create().attributes

        assert attributes["host.id"] == "mine"
        assert attributes["cloud.platform"] == "aws_ecs"
        assert attributes["host.name"] == _AWS_ATTRIBUTES["host.name"]

    def test_otel_resource_attributes_win_when_otel_is_named_first(self, monkeypatch):
        monkeypatch.setenv(OTEL_EXPERIMENTAL_RESOURCE_DETECTORS, "otel,process")
        monkeypatch.setenv(OTEL_RESOURCE_ATTRIBUTES, "cloud.platform=mine")
        with cloud_detectors_in_environment():
            attributes = Resource.create().attributes

        assert attributes["cloud.platform"] == "mine"

    def test_adds_nothing_when_turned_off(self, monkeypatch):
        monkeypatch.setenv(DASH0_AWS_RESOURCE_DETECTION, "false")
        monkeypatch.setenv(OTEL_EXPERIMENTAL_RESOURCE_DETECTORS, "dash0_aws")
        with cloud_detectors_in_environment():
            attributes = Resource.create().attributes

        assert "cloud.provider" not in attributes


class TestDash0AwsResourceDetector:
    def test_reports_what_detection_finds(self):
        attributes = Dash0AwsResourceDetector().detect().attributes
        assert attributes["cloud.provider"] == "aws"

    def test_reports_nothing_when_turned_off(self, monkeypatch):
        monkeypatch.setenv(DASH0_AWS_RESOURCE_DETECTION, "false")
        monkeypatch.setattr(
            resource_module,
            "detect_aws",
            lambda *_args: pytest.fail("detected while turned off"),
        )
        assert Dash0AwsResourceDetector().detect().attributes == {}

    def test_never_raises(self, monkeypatch, caplog):
        def fail(*_args):
            raise OSError("unreadable")

        monkeypatch.setattr(resource_module, "detect_aws", fail)
        with caplog.at_level(logging.DEBUG):
            assert Dash0AwsResourceDetector().detect().attributes == {}
        assert [record.levelno for record in caplog.records] == [logging.DEBUG]


def _load(tmp_path, content):
    config_file = tmp_path / "otel-config.yaml"
    config_file.write_text(content, encoding="utf8")
    return load_config_file(str(config_file))


def _detector_names(config):
    names = []
    for entry in config.resource.detection_development.detectors:
        names.extend(
            field.name
            for field in fields(entry)
            if field.init and getattr(entry, field.name) is not None
        )
        names.extend(entry.additional_properties)
    return names


def _file_resource(tmp_path, content):
    config = file_with_cloud_detectors(_load(tmp_path, content))
    return create_resource(config.resource).attributes


class TestFileWithCloudDetectors:
    def test_adds_dash0_aws_to_a_file_without_a_resource(self, tmp_path):
        attributes = _file_resource(tmp_path, 'file_format: "1.0"\n')

        assert attributes["cloud.provider"] == "aws"
        assert attributes["container.image.tags"] == ("2023",)

    def test_adds_dash0_aws_to_a_file_without_detection(self, tmp_path):
        content = """\
file_format: "1.0"
resource:
  attributes:
    - name: service.name
      value: checkout
"""
        attributes = _file_resource(tmp_path, content)

        assert attributes["cloud.provider"] == "aws"
        assert attributes["service.name"] == "checkout"

    def test_runs_after_the_generic_detectors(self, tmp_path):
        content = """\
file_format: "1.0"
resource:
  detection/development:
    detectors:
      - host:
      - dash0_distribution:
"""
        config = file_with_cloud_detectors(_load(tmp_path, content))

        assert _detector_names(config) == ["host", "dash0_distribution", "dash0_aws"]
        attributes = create_resource(config.resource).attributes
        assert attributes["host.name"] == _AWS_ATTRIBUTES["host.name"]

    def test_attributes_in_the_file_win(self, tmp_path):
        content = """\
file_format: "1.0"
resource:
  attributes_list: cloud.platform=from-list
  attributes:
    - name: host.id
      value: from-file
  detection/development:
    detectors:
      - host:
"""
        attributes = _file_resource(tmp_path, content)

        assert attributes["host.id"] == "from-file"
        assert attributes["cloud.platform"] == "from-list"
        assert attributes["cloud.provider"] == "aws"

    def test_applies_the_files_attribute_filter(self, tmp_path):
        content = """\
file_format: "1.0"
resource:
  detection/development:
    attributes:
      excluded: ["host.*"]
"""
        attributes = _file_resource(tmp_path, content)

        assert "host.id" not in attributes
        assert attributes["cloud.provider"] == "aws"

    def test_moves_a_named_dash0_aws_last_without_a_second_entry(self, tmp_path):
        content = """\
file_format: "1.0"
resource:
  detection/development:
    detectors:
      - dash0_aws:
      - host:
"""
        config = file_with_cloud_detectors(_load(tmp_path, content))

        assert _detector_names(config) == ["host", "dash0_aws"]

    def test_replaces_the_upstream_ec2_ecs_and_eks_detectors(self, tmp_path, caplog):
        content = """\
file_format: "1.0"
resource:
  detection/development:
    detectors:
      - aws_ec2:
      - aws_ecs:
      - aws_eks:
      - aws_lambda:
      - aws_elastic_beanstalk:
"""
        config = file_with_cloud_detectors(_load(tmp_path, content))

        assert _detector_names(config) == [
            "aws_lambda",
            "aws_elastic_beanstalk",
            "dash0_aws",
        ]
        assert _warnings(caplog) == [
            f"dash0: The configuration file names the upstream {name} resource"
            " detector; using dash0_aws in its place. Set"
            " DASH0_AWS_RESOURCE_DETECTION=false to keep it."
            for name in ("aws_ec2", "aws_ecs", "aws_eks")
        ]

    def test_adds_nothing_where_local_state_shows_no_aws_platform(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(
            cloud_configuration, "_platform_is_known", lambda _detector: False
        )
        config = file_with_cloud_detectors(_load(tmp_path, 'file_format: "1.0"\n'))

        assert config.resource is None

    def test_leaves_the_file_as_it_is_when_turned_off(
        self, tmp_path, monkeypatch, caplog
    ):
        monkeypatch.setenv(DASH0_AWS_RESOURCE_DETECTION, "false")
        content = """\
file_format: "1.0"
resource:
  detection/development:
    detectors:
      - aws_ec2:
      - host:
"""
        config = file_with_cloud_detectors(_load(tmp_path, content))

        assert _detector_names(config) == ["aws_ec2", "host"]
        assert _warnings(caplog) == []

    def test_drops_a_named_dash0_aws_when_turned_off(
        self, tmp_path, monkeypatch, caplog
    ):
        monkeypatch.setenv(DASH0_AWS_RESOURCE_DETECTION, "false")
        content = """\
file_format: "1.0"
resource:
  detection/development:
    detectors:
      - dash0_aws:
      - host:
"""
        config = file_with_cloud_detectors(_load(tmp_path, content))

        assert _detector_names(config) == ["host"]
        assert _warnings(caplog) == [
            "dash0: The configuration file names dash0_aws, but"
            " DASH0_AWS_RESOURCE_DETECTION=false turns it off."
        ]
        assert "cloud.provider" not in create_resource(config.resource).attributes

    def test_leaves_a_configuration_it_cannot_read_unchanged(self):
        config = {"file_format": "1.0"}
        assert file_with_cloud_detectors(config) == {"file_format": "1.0"}


def _on_gcp(detector):
    return detector.name == DASH0_GCP


def _on_a_gcp_fixture(monkeypatch, scenario):
    """Run the real platform checks against a GCP fixture's root and variables."""
    directory = _GCP_FIXTURES / scenario
    monkeypatch.setattr(cloud_configuration, "_ROOT", str(directory / "root"))
    monkeypatch.setattr(
        cloud_configuration, "_platform_is_known", _REAL_PLATFORM_IS_KNOWN
    )
    env = loads((directory / "env.json").read_text(encoding="utf8"))
    for variable, value in env.items():
        monkeypatch.setenv(variable, value)


class TestGcpEnvironmentResourceDetectors:
    @pytest.mark.parametrize(
        ("configured", "expected"),
        [
            ("", "dash0_gcp"),
            ("host,os", "host,os,dash0_gcp"),
            ("host,otel,process", "host,dash0_gcp,otel,process"),
            ("dash0_gcp,host", "host,dash0_gcp"),
        ],
    )
    def test_places_dash0_gcp_last_or_before_otel(self, configured, expected):
        assert environment_resource_detectors(configured, [DASH0_GCP]) == expected

    def test_places_both_cloud_detectors(self):
        result = environment_resource_detectors("host,otel", [DASH0_AWS, DASH0_GCP])
        assert result == "host,dash0_aws,dash0_gcp,otel"

    def test_replaces_the_upstream_gcp_detectors(self, caplog):
        configured = "gcp,host,gcp_resource_detector"

        result = environment_resource_detectors(configured, [DASH0_GCP])

        assert result == "host,dash0_gcp"
        assert _warnings(caplog) == [
            f"dash0: OTEL_EXPERIMENTAL_RESOURCE_DETECTORS names the upstream {name}"
            " resource detector; using dash0_gcp in its place. Set"
            " DASH0_GCP_RESOURCE_DETECTION=false to keep it."
            for name in ("gcp", "gcp_resource_detector")
        ]

    def test_replaces_the_upstream_gcp_detectors_off_gcp_too(self, caplog):
        assert environment_resource_detectors("gcp,host", []) == "host"
        assert len(_warnings(caplog)) == 1

    @pytest.mark.parametrize(
        "scenario", ["cloud-functions-gen1", "app-engine", "cloud-run-worker-pool"]
    )
    def test_keeps_the_upstream_gcp_detectors_on_out_of_scope_platforms(
        self, monkeypatch, caplog, scenario
    ):
        _on_a_gcp_fixture(monkeypatch, scenario)

        assert environment_resource_detectors("gcp,host", []) is None
        assert _warnings(caplog) == []

    def test_keeps_the_upstream_gcp_detectors_on_a_cloud_run_instance(
        self, monkeypatch, caplog
    ):
        root = _GCP_FIXTURES / "cloud-run-worker-pool" / "root"
        monkeypatch.setattr(cloud_configuration, "_ROOT", str(root))
        monkeypatch.setattr(
            cloud_configuration, "_platform_is_known", _REAL_PLATFORM_IS_KNOWN
        )
        monkeypatch.setenv("CLOUD_RUN_INSTANCE", "my-instance")

        assert environment_resource_detectors("gcp,host", []) is None
        assert _warnings(caplog) == []

    def test_expands_the_wildcard_without_the_upstream_gcp_detectors(
        self, monkeypatch, caplog
    ):
        monkeypatch.setattr(
            cloud_configuration,
            "_registered_detector_names",
            lambda: {"otel", "host", "dash0_gcp", "dash0_aws", "gcp", "aws_lambda"},
        )

        result = environment_resource_detectors("*", [DASH0_GCP])

        assert result == "aws_lambda,host,dash0_gcp"
        assert len(_warnings(caplog)) == 1

    def test_leaves_everything_as_configured_when_turned_off(self, monkeypatch, caplog):
        monkeypatch.setenv(DASH0_GCP_RESOURCE_DETECTION, "False")

        assert environment_resource_detectors("gcp,host", [DASH0_GCP]) is None
        assert _warnings(caplog) == []

    def test_drops_a_named_dash0_gcp_when_turned_off(self, monkeypatch, caplog):
        monkeypatch.setenv(DASH0_GCP_RESOURCE_DETECTION, "false")

        assert environment_resource_detectors("host,dash0_gcp", []) == "host"
        assert _warnings(caplog) == [
            "dash0: OTEL_EXPERIMENTAL_RESOURCE_DETECTORS names dash0_gcp, but"
            " DASH0_GCP_RESOURCE_DETECTION=false turns it off."
        ]

    def test_turning_one_off_leaves_the_other_on(self, monkeypatch):
        monkeypatch.setenv(DASH0_AWS_RESOURCE_DETECTION, "false")

        result = environment_resource_detectors(
            "aws_ec2,gcp,host", [DASH0_AWS, DASH0_GCP]
        )

        assert result == "aws_ec2,host,dash0_gcp"


class TestGcpInEnvironment:
    @pytest.mark.parametrize(
        "scenario",
        [
            "gce-debian12-x86",
            "gce-container",
            "cloud-run-service-gen1",
            "cloud-run-service-gen2",
            "cloud-run-job",
            "cloud-run-function-functions-deploy",
        ],
    )
    def test_adds_dash0_gcp_where_local_state_shows_gcp(self, monkeypatch, scenario):
        from os import environ

        _on_a_gcp_fixture(monkeypatch, scenario)
        with cloud_detectors_in_environment():
            assert environ[OTEL_EXPERIMENTAL_RESOURCE_DETECTORS] == "dash0_gcp"

    @pytest.mark.parametrize(
        "scenario",
        [
            "gke-pod",
            "kubernetes-env-only",
            "kubernetes-hosts-file-only",
            "app-engine",
            "off-gcp-ec2",
            "off-gcp-kvm",
            "off-gcp-no-sysfs",
        ],
    )
    def test_adds_nothing_elsewhere(self, monkeypatch, scenario):
        from os import environ

        _on_a_gcp_fixture(monkeypatch, scenario)
        monkeypatch.setattr(
            cloud_configuration,
            "_platform_is_known",
            lambda detector: (
                detector.name == DASH0_GCP and _REAL_PLATFORM_IS_KNOWN(detector)
            ),
        )
        with cloud_detectors_in_environment():
            assert OTEL_EXPERIMENTAL_RESOURCE_DETECTORS not in environ

    def test_adds_nothing_when_turned_off(self, monkeypatch):
        """The ``opt-out`` fixture: a Compute Engine VM with the variable ``false``."""
        from os import environ

        _on_a_gcp_fixture(monkeypatch, "opt-out")
        with cloud_detectors_in_environment():
            assert OTEL_EXPERIMENTAL_RESOURCE_DETECTORS not in environ


class TestGcpPrecedenceOnTheEnvironmentPath:
    @pytest.fixture(autouse=True)
    def _on_gcp(self, monkeypatch):
        monkeypatch.setattr(cloud_configuration, "_platform_is_known", _on_gcp)

    def test_runs_after_the_generic_detectors(self, monkeypatch):
        monkeypatch.setenv(OTEL_EXPERIMENTAL_RESOURCE_DETECTORS, "host")
        with cloud_detectors_in_environment():
            attributes = Resource.create().attributes

        assert attributes["host.id"] == _GCP_ATTRIBUTES["host.id"]
        assert attributes["host.name"] == _GCP_ATTRIBUTES["host.name"]
        assert attributes["cloud.platform"] == "gcp_compute_engine"

    def test_otel_resource_attributes_win(self, monkeypatch):
        monkeypatch.setenv(OTEL_EXPERIMENTAL_RESOURCE_DETECTORS, "host")
        monkeypatch.setenv(OTEL_RESOURCE_ATTRIBUTES, "host.id=mine,cloud.region=x")
        with cloud_detectors_in_environment():
            attributes = Resource.create().attributes

        assert attributes["host.id"] == "mine"
        assert attributes["cloud.region"] == "x"
        assert attributes["cloud.account.id"] == "example-project"

    def test_adds_nothing_when_turned_off(self, monkeypatch):
        monkeypatch.setenv(DASH0_GCP_RESOURCE_DETECTION, "false")
        monkeypatch.setenv(OTEL_EXPERIMENTAL_RESOURCE_DETECTORS, "dash0_gcp")
        with cloud_detectors_in_environment():
            attributes = Resource.create().attributes

        assert "cloud.provider" not in attributes


class TestDash0GcpResourceDetector:
    def test_reports_what_detection_finds(self):
        attributes = Dash0GcpResourceDetector().detect().attributes
        assert attributes["cloud.provider"] == "gcp"

    def test_reports_nothing_when_turned_off(self, monkeypatch):
        monkeypatch.setenv(DASH0_GCP_RESOURCE_DETECTION, "false")
        monkeypatch.setattr(
            resource_module,
            "detect_gcp",
            lambda *_args: pytest.fail("detected while turned off"),
        )
        assert Dash0GcpResourceDetector().detect().attributes == {}

    def test_never_raises(self, monkeypatch, caplog):
        def fail(*_args):
            raise OSError("unreadable")

        monkeypatch.setattr(resource_module, "detect_gcp", fail)
        with caplog.at_level(logging.DEBUG):
            assert Dash0GcpResourceDetector().detect().attributes == {}
        assert [record.levelno for record in caplog.records] == [logging.DEBUG]


class TestFileWithDash0Gcp:
    @pytest.fixture(autouse=True)
    def _on_gcp(self, monkeypatch):
        monkeypatch.setattr(cloud_configuration, "_platform_is_known", _on_gcp)

    def test_adds_dash0_gcp_after_the_generic_detectors(self, tmp_path):
        content = """\
file_format: "1.0"
resource:
  detection/development:
    detectors:
      - host:
"""
        config = file_with_cloud_detectors(_load(tmp_path, content))

        assert _detector_names(config) == ["host", "dash0_gcp"]
        attributes = create_resource(config.resource).attributes
        assert attributes["host.id"] == _GCP_ATTRIBUTES["host.id"]
        assert attributes["host.name"] == _GCP_ATTRIBUTES["host.name"]

    def test_adds_both_cloud_detectors(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            cloud_configuration, "_platform_is_known", lambda _detector: True
        )
        config = file_with_cloud_detectors(_load(tmp_path, 'file_format: "1.0"\n'))

        assert _detector_names(config) == ["dash0_aws", "dash0_gcp"]

    def test_attributes_in_the_file_win(self, tmp_path):
        content = """\
file_format: "1.0"
resource:
  attributes_list: cloud.account.id=from-list
  attributes:
    - name: host.id
      value: from-file
"""
        attributes = _file_resource(tmp_path, content)

        assert attributes["host.id"] == "from-file"
        assert attributes["cloud.account.id"] == "from-list"
        assert attributes["cloud.provider"] == "gcp"

    def test_replaces_the_upstream_gcp_detectors(self, tmp_path, caplog):
        content = """\
file_format: "1.0"
resource:
  detection/development:
    detectors:
      - gcp:
      - host:
      - gcp_resource_detector:
"""
        config = file_with_cloud_detectors(_load(tmp_path, content))

        assert _detector_names(config) == ["host", "dash0_gcp"]
        assert _warnings(caplog) == [
            f"dash0: The configuration file names the upstream {name} resource"
            " detector; using dash0_gcp in its place. Set"
            " DASH0_GCP_RESOURCE_DETECTION=false to keep it."
            for name in ("gcp", "gcp_resource_detector")
        ]

    def test_keeps_the_upstream_gcp_detector_on_out_of_scope_platforms(
        self, tmp_path, monkeypatch, caplog
    ):
        _on_a_gcp_fixture(monkeypatch, "app-engine")
        content = """\
file_format: "1.0"
resource:
  detection/development:
    detectors:
      - gcp:
"""
        config = file_with_cloud_detectors(_load(tmp_path, content))

        assert _detector_names(config) == ["gcp"]
        assert _warnings(caplog) == []

    def test_keeps_a_named_dash0_gcp_once(self, tmp_path):
        content = """\
file_format: "1.0"
resource:
  detection/development:
    detectors:
      - dash0_gcp:
      - host:
"""
        config = file_with_cloud_detectors(_load(tmp_path, content))

        assert _detector_names(config) == ["host", "dash0_gcp"]

    def test_drops_a_named_dash0_gcp_when_turned_off(
        self, tmp_path, monkeypatch, caplog
    ):
        monkeypatch.setenv(DASH0_GCP_RESOURCE_DETECTION, "false")
        content = """\
file_format: "1.0"
resource:
  detection/development:
    detectors:
      - dash0_gcp:
      - gcp:
"""
        config = file_with_cloud_detectors(_load(tmp_path, content))

        assert _detector_names(config) == ["gcp"]
        assert _warnings(caplog) == [
            "dash0: The configuration file names dash0_gcp, but"
            " DASH0_GCP_RESOURCE_DETECTION=false turns it off."
        ]
