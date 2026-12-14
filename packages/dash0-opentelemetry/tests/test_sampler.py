"""The sampler the SDK ends up with when the user sets none, and when they do.

When the user sets no sampler, the distribution makes the SDK use
``always_on``, so a caller that sends a ``traceparent`` with the sampled flag
off cannot silence this process. A sampler the user sets always wins.

- Under environment configuration the configurator passes ``ALWAYS_ON`` to the
  SDK when ``OTEL_TRACES_SAMPLER`` is unset or empty. It never writes the
  variable, so child processes keep their own default.
- Under a configuration file it replaces the sampler on the tracer provider
  the SDK built, but only when that sampler is the configuration package's
  shared default instance, which is what a file without ``sampler`` gets.

The tests come in three layers:

1. The identity contract the file default relies on, checked against the
   vendored configuration package, so a re-vendor that breaks it fails here.
2. The replacement function and the configurator's wiring, in process.
3. End to end, in a subprocess per case, because the SDK installs its global
   providers only once per process. Each run configures the distribution as
   ``opentelemetry-instrument`` does, starts a span under an unsampled remote
   parent and reports what happened.
"""

from json import loads
from os import environ
from subprocess import run
from sys import executable
from textwrap import dedent

import pytest
from dash0.opentelemetry import configurator as configurator_module
from dash0.opentelemetry._environment_variables import (
    DASH0_OTEL_COLLECTOR_BASE_URL,
    OTEL_TRACES_SAMPLER,
)
from dash0.opentelemetry.configurator import (
    Dash0Configurator,
    _default_the_file_sampler_to_always_on,
)
from opentelemetry import configuration
from opentelemetry._configuration._tracer_provider import (
    _DEFAULT_SAMPLER,
    create_tracer_provider,
)
from opentelemetry.configuration import load_config_file
from opentelemetry.sdk import _configuration as sdk_configuration
from opentelemetry.sdk.environment_variables import OTEL_CONFIG_FILE
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.sampling import ALWAYS_ON
from opentelemetry.trace import NoOpTracerProvider, ProxyTracerProvider

_TRACER_PROVIDER = """\
file_format: "1.0"
tracer_provider:
  processors:
    - simple:
        exporter:
          console: {}
"""

# Samplers a file can declare. Each one must survive untouched, including the
# two that are equal to the default but were written by the user.
_DECLARED_SAMPLERS = {
    "parent_based_with_always_on_root": """\
  sampler:
    parent_based:
      root:
        always_on: {}
""",
    "parent_based_with_no_options": """\
  sampler:
    parent_based: {}
""",
    "always_on": """\
  sampler:
    always_on: {}
""",
    "always_off": """\
  sampler:
    always_off: {}
""",
    "trace_id_ratio_based": """\
  sampler:
    trace_id_ratio_based:
      ratio: 0.5
""",
}

_WITHOUT_TRACER_PROVIDER = 'file_format: "1.0"\n'


def _config_file(tmp_path, content, name="otel-config.yaml"):
    path = tmp_path / name
    path.write_text(content, encoding="utf8")
    return path


def _tracer_provider_from_file(tmp_path, content):
    config = load_config_file(str(_config_file(tmp_path, content)))
    return create_tracer_provider(config.tracer_provider)


# 1. The identity contract with the vendored configuration package.


def test_a_file_without_a_sampler_gets_the_shared_default_instance(tmp_path):
    """The file default depends on this. If a re-vendored package builds a fresh
    default each time, the distribution stops defaulting to ``always_on``."""
    tracer_provider = _tracer_provider_from_file(tmp_path, _TRACER_PROVIDER)

    assert tracer_provider.sampler is _DEFAULT_SAMPLER


@pytest.mark.parametrize("declaration", _DECLARED_SAMPLERS)
def test_a_declared_sampler_is_never_the_shared_default_instance(declaration, tmp_path):
    """If a re-vendored package handed out the shared instance for a declared
    sampler, the distribution would override what the user wrote."""
    tracer_provider = _tracer_provider_from_file(
        tmp_path, _TRACER_PROVIDER + _DECLARED_SAMPLERS[declaration]
    )

    assert tracer_provider.sampler is not _DEFAULT_SAMPLER


def test_a_declared_parent_based_sampler_equals_the_default_in_value(tmp_path):
    """Why identity and not value: the two describe themselves identically."""
    declared = _tracer_provider_from_file(
        tmp_path,
        _TRACER_PROVIDER + _DECLARED_SAMPLERS["parent_based_with_always_on_root"],
    ).sampler

    assert declared.get_description() == _DEFAULT_SAMPLER.get_description()


# 2a. The replacement function.


def test_the_shared_default_is_replaced_with_always_on(tmp_path):
    tracer_provider = _tracer_provider_from_file(tmp_path, _TRACER_PROVIDER)

    _default_the_file_sampler_to_always_on(tracer_provider)

    assert tracer_provider.sampler is ALWAYS_ON


@pytest.mark.parametrize("declaration", _DECLARED_SAMPLERS)
def test_a_declared_sampler_is_left_as_the_same_object(declaration, tmp_path):
    tracer_provider = _tracer_provider_from_file(
        tmp_path, _TRACER_PROVIDER + _DECLARED_SAMPLERS[declaration]
    )
    declared = tracer_provider.sampler

    _default_the_file_sampler_to_always_on(tracer_provider)

    assert tracer_provider.sampler is declared


@pytest.mark.parametrize(
    "tracer_provider",
    [ProxyTracerProvider(), NoOpTracerProvider(), None],
    ids=["proxy", "no-op", "none"],
)
def test_a_provider_without_a_sampler_is_left_alone(tracer_provider):
    """What the global holds when a file has no ``tracer_provider``."""
    _default_the_file_sampler_to_always_on(tracer_provider)


def test_a_provider_built_from_the_environment_is_left_alone(monkeypatch):
    """The SDK's own environment default is a different object, so the file
    logic can never touch a provider it did not build."""
    monkeypatch.delenv(OTEL_TRACES_SAMPLER, raising=False)
    tracer_provider = TracerProvider()
    sampler = tracer_provider.sampler

    _default_the_file_sampler_to_always_on(tracer_provider)

    assert tracer_provider.sampler is sampler


# 2b. The configurator's wiring, with the SDK replaced by recorders.


@pytest.fixture
def sdk(monkeypatch, tmp_path):
    """Record what the configurator hands the SDK, without installing providers."""
    for variable in (OTEL_CONFIG_FILE, OTEL_TRACES_SAMPLER):
        # setenv first so monkeypatch restores the variable even when the
        # configurator sets it during the test.
        monkeypatch.setenv(variable, "")
        monkeypatch.delenv(variable)
    monkeypatch.setenv(DASH0_OTEL_COLLECTOR_BASE_URL, "http://collector:4318")
    monkeypatch.setattr(
        configurator_module.settings,
        "_DEFAULT_CONFIG_FILE",
        str(tmp_path / "missing.yaml"),
    )
    monkeypatch.setattr(configurator_module, "_sdk_configuration_error", None)
    calls = {"components": [], "configured": [], "defaulted": []}
    monkeypatch.setattr(
        sdk_configuration,
        "_initialize_components",
        lambda **kwargs: calls["components"].append(kwargs),
    )
    monkeypatch.setattr(configuration, "configure_sdk", calls["configured"].append)
    monkeypatch.setattr(
        configurator_module,
        "_default_the_file_sampler_to_always_on",
        calls["defaulted"].append,
    )
    return calls


@pytest.mark.parametrize("unset_value", [None, ""])
def test_environment_configuration_passes_always_on_when_no_sampler_is_set(
    unset_value, sdk, monkeypatch
):
    if unset_value is not None:
        monkeypatch.setenv(OTEL_TRACES_SAMPLER, unset_value)

    Dash0Configurator()._configure(auto_instrumentation_version="0.0.0")

    (kwargs,) = sdk["components"]
    assert kwargs["sampler"] is ALWAYS_ON
    assert kwargs["auto_instrumentation_version"] == "0.0.0"
    assert sdk["defaulted"] == []


def test_environment_configuration_passes_no_sampler_when_the_user_set_one(
    sdk, monkeypatch
):
    """The SDK then reads ``OTEL_TRACES_SAMPLER`` itself."""
    monkeypatch.setenv(OTEL_TRACES_SAMPLER, "parentbased_always_on")

    Dash0Configurator()._configure()

    (kwargs,) = sdk["components"]
    assert "sampler" not in kwargs


def test_environment_configuration_keeps_a_sampler_passed_by_the_caller(sdk):
    sampler = object()

    Dash0Configurator()._configure(sampler=sampler)

    (kwargs,) = sdk["components"]
    assert kwargs["sampler"] is sampler


def test_config_file_gets_no_sampler_argument_and_the_provider_is_checked(
    sdk, tmp_path, monkeypatch, caplog
):
    """The SDK ignores configurator arguments on the file path and logs their
    names, so a ``sampler`` argument there would only add to that warning.
    ``auto_instrumentation_version`` is the one ``opentelemetry-instrument``
    always passes."""
    monkeypatch.setenv(OTEL_CONFIG_FILE, str(_config_file(tmp_path, _TRACER_PROVIDER)))

    Dash0Configurator()._configure(auto_instrumentation_version="0.0.0")

    assert "'auto_instrumentation_version'" in caplog.text
    assert "'sampler'" not in caplog.text
    assert sdk["components"] == []
    assert len(sdk["configured"]) == 1
    assert len(sdk["defaulted"]) == 1


def test_default_config_file_provider_is_checked(sdk, tmp_path, monkeypatch):
    default_config_file = _config_file(tmp_path, _TRACER_PROVIDER, "default.yaml")
    monkeypatch.setattr(
        configurator_module.settings, "_DEFAULT_CONFIG_FILE", str(default_config_file)
    )

    Dash0Configurator()._configure()

    assert len(sdk["configured"]) == 1
    assert len(sdk["defaulted"]) == 1


def test_failed_file_configuration_leaves_the_provider_unchecked(
    sdk, tmp_path, monkeypatch
):
    monkeypatch.setenv(OTEL_CONFIG_FILE, str(tmp_path / "missing.yaml"))

    Dash0Configurator()._configure()

    assert configurator_module.sdk_configuration_error() is not None
    assert sdk["defaulted"] == []


# 3. End to end, one subprocess per case.

_RUNNER = dedent(
    """\
    import json
    import sys
    from os import environ
    from subprocess import run

    from dash0.opentelemetry import settings

    settings._DEFAULT_CONFIG_FILE = sys.argv[1]

    from dash0.opentelemetry.configurator import (
        Dash0Configurator,
        sdk_configuration_error,
    )
    from dash0.opentelemetry.distro import Dash0Distro
    from opentelemetry import trace
    from opentelemetry.trace import (
        NonRecordingSpan,
        SpanContext,
        TraceFlags,
        set_span_in_context,
    )

    # What opentelemetry-instrument does, in the same order.
    Dash0Distro().configure()
    Dash0Configurator().configure(auto_instrumentation_version="0.0.0")

    unsampled_remote_parent = set_span_in_context(
        NonRecordingSpan(
            SpanContext(
                trace_id=0x4BF92F3577B34DA6A3CE929D0E0E4736,
                span_id=0x00F067AA0BA902B7,
                is_remote=True,
                trace_flags=TraceFlags(TraceFlags.DEFAULT),
            )
        )
    )


    def sampled_under_unsampled_parent(scope):
        span = trace.get_tracer(scope).start_span(
            "request", context=unsampled_remote_parent
        )
        span.end()
        return span.get_span_context().trace_flags.sampled


    tracer_provider = trace.get_tracer_provider()
    sampler = getattr(tracer_provider, "sampler", None)
    child = run(
        [
            sys.executable,
            "-c",
            "import os; print(repr(os.environ.get('OTEL_TRACES_SAMPLER')))",
        ],
        capture_output=True,
        check=True,
        text=True,
    )
    error = sdk_configuration_error()
    print(
        "RESULT "
        + json.dumps(
            {
                "error": None if error is None else repr(error),
                "tracer_provider": type(tracer_provider).__name__,
                "sampler": None if sampler is None else type(sampler).__name__,
                "sampled": sampled_under_unsampled_parent("application"),
                # The scope the bootstrap span uses. The provider caches
                # tracers, so this one was created before the default landed
                # if the order is wrong.
                "bootstrap_scope_sampled": sampled_under_unsampled_parent(
                    "dash0-python-distribution"
                ),
                "environment": environ.get("OTEL_TRACES_SAMPLER"),
                "child_environment": child.stdout.strip(),
            }
        )
    )
    """
)


def _run_distribution(tmp_path, variables=None, default_config_file=None):
    environment = {
        name: value
        for name, value in environ.items()
        if not name.startswith(("OTEL_", "DASH0_"))
    }
    environment.update(
        {
            DASH0_OTEL_COLLECTOR_BASE_URL: "http://collector:4318",
            # Keep the run offline; the sampler does not depend on the exporter.
            "OTEL_TRACES_EXPORTER": "console",
            "OTEL_METRICS_EXPORTER": "none",
            "OTEL_LOGS_EXPORTER": "none",
        }
    )
    environment.update(variables or {})
    default_path = default_config_file or tmp_path / "no-default-file.yaml"
    completed = run(
        [executable, "-c", _RUNNER, str(default_path)],
        capture_output=True,
        env=environment,
        text=True,
        timeout=60,
    )
    assert completed.returncode == 0, completed.stderr
    (line,) = (
        line for line in completed.stdout.splitlines() if line.startswith("RESULT ")
    )
    result = loads(line.removeprefix("RESULT "))
    assert result["error"] is None, result["error"]
    return result


@pytest.mark.parametrize("unset_value", [None, ""])
def test_end_to_end_environment_without_sampler_records_and_writes_nothing(
    unset_value, tmp_path
):
    variables = {} if unset_value is None else {OTEL_TRACES_SAMPLER: unset_value}

    result = _run_distribution(tmp_path, variables)

    assert result["sampler"] == "StaticSampler"
    assert result["sampled"] is True
    assert result["environment"] == unset_value
    assert result["child_environment"] == repr(unset_value)


@pytest.mark.parametrize(
    "variables",
    [
        {OTEL_TRACES_SAMPLER: "parentbased_always_on"},
        {
            OTEL_TRACES_SAMPLER: "parentbased_traceidratio",
            "OTEL_TRACES_SAMPLER_ARG": "1.0",
        },
        {OTEL_TRACES_SAMPLER: "always_off"},
    ],
    ids=["parentbased_always_on", "parentbased_traceidratio", "always_off"],
)
def test_end_to_end_environment_keeps_the_sampler_the_user_set(variables, tmp_path):
    result = _run_distribution(tmp_path, variables)

    assert result["sampled"] is False
    assert result["environment"] == variables[OTEL_TRACES_SAMPLER]


@pytest.fixture(params=["OTEL_CONFIG_FILE", "default file"])
def run_with_config_file(request, tmp_path):
    """Run the distribution from a file, named either way the distro supports."""

    def run_with(content, variables=None):
        path = _config_file(tmp_path, content)
        if request.param == "OTEL_CONFIG_FILE":
            return _run_distribution(
                tmp_path, {OTEL_CONFIG_FILE: str(path), **(variables or {})}
            )
        return _run_distribution(tmp_path, variables, default_config_file=path)

    return run_with


def test_end_to_end_file_without_sampler_records_and_writes_nothing(
    run_with_config_file,
):
    result = run_with_config_file(_TRACER_PROVIDER)

    assert result["tracer_provider"] == "TracerProvider"
    assert result["sampler"] == "StaticSampler"
    assert result["sampled"] is True
    assert result["environment"] is None
    assert result["child_environment"] == "None"


@pytest.mark.parametrize(
    ("declaration", "sampled"),
    [
        ("parent_based_with_always_on_root", False),
        ("parent_based_with_no_options", False),
        ("always_off", False),
        ("always_on", True),
    ],
)
def test_end_to_end_file_keeps_the_sampler_the_user_declared(
    declaration, sampled, run_with_config_file
):
    result = run_with_config_file(_TRACER_PROVIDER + _DECLARED_SAMPLERS[declaration])

    assert result["sampled"] is sampled


def test_end_to_end_file_ignores_otel_traces_sampler(run_with_config_file):
    """A configuration file is the whole configuration: it never reads the
    variable, so the variable neither overrides the file's default nor is
    rewritten by the distribution."""
    result = run_with_config_file(
        _TRACER_PROVIDER, {OTEL_TRACES_SAMPLER: "parentbased_always_on"}
    )

    assert result["sampled"] is True
    assert result["environment"] == "parentbased_always_on"


def test_end_to_end_file_without_tracer_provider_configures_no_tracing(
    run_with_config_file,
):
    result = run_with_config_file(_WITHOUT_TRACER_PROVIDER)

    assert result["tracer_provider"] == "ProxyTracerProvider"
    assert result["sampler"] is None
    assert result["sampled"] is False


@pytest.mark.parametrize("mode", ["environment", "file"])
def test_end_to_end_default_lands_before_the_bootstrap_tracer_exists(mode, tmp_path):
    """The bootstrap span is the first tracer the distribution creates, and the
    provider caches tracers with the sampler they were created with."""
    variables = {"DASH0_BOOTSTRAP_SPAN": "startup"}
    if mode == "file":
        variables[OTEL_CONFIG_FILE] = str(_config_file(tmp_path, _TRACER_PROVIDER))

    result = _run_distribution(tmp_path, variables)

    assert result["bootstrap_scope_sampled"] is True
