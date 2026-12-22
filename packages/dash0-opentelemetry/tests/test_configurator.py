"""Which configuration the configurator hands to the SDK at startup.

``configure_sdk`` installs global providers that a process accepts only once,
and ``_initialize_components`` does the same on the environment-variable path,
so both are replaced with recorders. ``load_config_file`` stays real wherever
the test needs to see the SDK's own error.
"""

import pytest
from dash0.opentelemetry import cloud_configuration
from dash0.opentelemetry import configurator as configurator_module
from dash0.opentelemetry import settings as settings_module
from dash0.opentelemetry._environment_variables import (
    DASH0_BOOTSTRAP_SPAN,
    DASH0_DISABLE,
    DASH0_FLUSH_ON_SIGTERM_SIGINT,
    DASH0_OTEL_COLLECTOR_BASE_URL,
)
from dash0.opentelemetry.configurator import Dash0Configurator
from opentelemetry import configuration
from opentelemetry.configuration import ConfigurationError
from opentelemetry.sdk import _configuration as sdk_configuration
from opentelemetry.sdk.environment_variables import (
    OTEL_CONFIG_FILE,
    OTEL_EXPERIMENTAL_RESOURCE_DETECTORS,
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for variable in (
        DASH0_DISABLE,
        DASH0_BOOTSTRAP_SPAN,
        DASH0_FLUSH_ON_SIGTERM_SIGINT,
        OTEL_CONFIG_FILE,
    ):
        # setenv first so monkeypatch restores the variable even when the
        # configurator sets it during the test.
        monkeypatch.setenv(variable, "")
        monkeypatch.delenv(variable)
    monkeypatch.setenv(DASH0_OTEL_COLLECTOR_BASE_URL, "http://collector:4318")
    monkeypatch.setattr(configurator_module, "_sdk_configuration_error", None)


@pytest.fixture
def default_config_file(tmp_path, monkeypatch):
    """Point the default path at a file in ``tmp_path`` that does not exist yet."""
    path = tmp_path / "etc" / "otel-config.yaml"
    monkeypatch.setattr(settings_module, "_DEFAULT_CONFIG_FILE", str(path))
    return path


@pytest.fixture
def sdk_calls(monkeypatch):
    """Record what the SDK configures from, without installing providers."""
    calls = {"loaded": [], "configured": [], "from_environment": 0}

    def record_load(path):
        calls["loaded"].append(str(path))
        return {"file_format": "1.0"}

    def record_environment(**_kwargs):
        calls["from_environment"] += 1

    monkeypatch.setattr(configuration, "load_config_file", record_load)
    monkeypatch.setattr(configuration, "configure_sdk", calls["configured"].append)
    monkeypatch.setattr(sdk_configuration, "_initialize_components", record_environment)
    return calls


def test_explicit_config_file_wins_over_default_file(
    tmp_path, default_config_file, sdk_calls, monkeypatch
):
    default_config_file.parent.mkdir()
    default_config_file.write_text('file_format: "1.0"\n')
    explicit = tmp_path / "explicit.yaml"
    explicit.write_text('file_format: "1.0"\n')
    monkeypatch.setenv(OTEL_CONFIG_FILE, str(explicit))

    Dash0Configurator()._configure()

    assert sdk_calls["loaded"] == [str(explicit)]
    assert sdk_calls["from_environment"] == 0


def test_explicit_missing_config_file_is_honored(
    tmp_path, default_config_file, monkeypatch
):
    default_config_file.parent.mkdir()
    default_config_file.write_text('file_format: "1.0"\n')
    missing = tmp_path / "missing.yaml"
    monkeypatch.setenv(OTEL_CONFIG_FILE, str(missing))
    configured = []
    monkeypatch.setattr(configuration, "configure_sdk", configured.append)

    Dash0Configurator()._configure()

    error = configurator_module.sdk_configuration_error()
    assert isinstance(error, ConfigurationError)
    assert "missing.yaml" in str(error)
    assert configured == []


@pytest.mark.parametrize("unset_value", [None, ""])
def test_default_config_file_is_used_when_variable_unset_or_empty(
    unset_value, default_config_file, sdk_calls, monkeypatch
):
    default_config_file.parent.mkdir()
    default_config_file.write_text('file_format: "1.0"\n')
    if unset_value is not None:
        monkeypatch.setenv(OTEL_CONFIG_FILE, unset_value)

    Dash0Configurator()._configure()

    assert sdk_calls["loaded"] == [str(default_config_file)]
    assert len(sdk_calls["configured"]) == 1
    assert sdk_calls["from_environment"] == 0
    # Child processes, including other languages' agents, must not inherit it.
    assert configurator_module.environ.get(OTEL_CONFIG_FILE) == unset_value


def test_environment_variables_configure_sdk_without_any_config_file(
    default_config_file, sdk_calls
):
    Dash0Configurator()._configure()

    assert sdk_calls["loaded"] == []
    assert sdk_calls["from_environment"] == 1
    assert OTEL_CONFIG_FILE not in configurator_module.environ


def test_environment_variables_get_dash0_aws_only_while_the_sdk_configures(
    default_config_file, monkeypatch
):
    seen = []
    monkeypatch.setattr(
        cloud_configuration,
        "_platform_is_known",
        lambda detector: detector.name == "dash0_aws",
    )
    monkeypatch.setattr(
        sdk_configuration,
        "_initialize_components",
        lambda **_kwargs: seen.append(
            configurator_module.environ.get(OTEL_EXPERIMENTAL_RESOURCE_DETECTORS)
        ),
    )
    monkeypatch.setenv(OTEL_EXPERIMENTAL_RESOURCE_DETECTORS, "host,aws_ec2")

    Dash0Configurator()._configure()

    assert seen == ["host,dash0_aws"]
    assert configurator_module.environ[OTEL_EXPERIMENTAL_RESOURCE_DETECTORS] == (
        "host,aws_ec2"
    )


def test_sdk_configuration_failure_is_caught_and_recorded(
    default_config_file, monkeypatch, caplog
):
    error = ValueError("target must be host:port with a numeric port")

    def raise_error(**_kwargs):
        raise error

    monkeypatch.setattr(sdk_configuration, "_initialize_components", raise_error)
    bootstrap_spans = []
    monkeypatch.setenv(DASH0_BOOTSTRAP_SPAN, "startup")
    monkeypatch.setattr(configurator_module.trace, "get_tracer", bootstrap_spans.append)

    Dash0Configurator()._configure()

    assert configurator_module.sdk_configuration_error() is error
    assert "SDK configuration failed" in caplog.text
    assert bootstrap_spans == []


def test_successful_configuration_records_no_error(default_config_file, sdk_calls):
    Dash0Configurator()._configure()

    assert configurator_module.sdk_configuration_error() is None


def test_sdk_configuration_failure_shuts_down_providers(
    default_config_file, monkeypatch
):
    shut_down = []

    class Provider:
        def __init__(self, name):
            self.name = name

        def shutdown(self):
            shut_down.append(self.name)

    def raise_error(**_kwargs):
        raise ValueError("target must be host:port with a numeric port")

    monkeypatch.setattr(sdk_configuration, "_initialize_components", raise_error)
    monkeypatch.setattr(
        configurator_module.trace, "get_tracer_provider", lambda: Provider("tracer")
    )
    monkeypatch.setattr(
        configurator_module.metrics, "get_meter_provider", lambda: Provider("meter")
    )
    monkeypatch.setattr(
        configurator_module._logs, "get_logger_provider", lambda: Provider("logger")
    )

    Dash0Configurator()._configure()

    assert shut_down == ["tracer", "meter", "logger"]


@pytest.mark.parametrize("explicit", [True, False])
def test_config_files_get_dash0_aws(
    explicit, tmp_path, default_config_file, monkeypatch
):
    configured = []
    monkeypatch.setattr(
        cloud_configuration,
        "_platform_is_known",
        lambda detector: detector.name == "dash0_aws",
    )
    monkeypatch.setattr(configuration, "configure_sdk", configured.append)
    if explicit:
        path = tmp_path / "explicit.yaml"
        monkeypatch.setenv(OTEL_CONFIG_FILE, str(path))
    else:
        path = default_config_file
        path.parent.mkdir()
    path.write_text('file_format: "1.0"\n')

    Dash0Configurator()._configure()

    (config,) = configured
    (entry,) = config.resource.detection_development.detectors
    assert entry.additional_properties == {"dash0_aws": None}
