"""Checks on the vendoring, not on the configuration semantics.

Upstream's suite covers what a configuration file means, and the fork's
``tests/test_generated_validator.py`` covers whether the generated validator
agrees with ``jsonschema``. Neither runs here. What is specific to this
repository is the packaging: that the shims resolve, that the dependency the
whole exercise exists to avoid is really absent, and that a configuration file
drives the distribution end to end.

The three tests named for an unset variable, for a bare propagator entry and
for a bare detector entry are the exception. They pin behaviour that a
re-vendor can reverse without a word, since the only check on the vendored
tree compares it with the fork rather than with what the previous release did.
"""

from http.server import BaseHTTPRequestHandler, HTTPServer
from importlib.metadata import requires
from pathlib import Path
from sys import modules
from threading import Thread

import pytest
from opentelemetry import configuration as public
from opentelemetry._configuration import _generated_validator
from opentelemetry._configuration._logger_provider import _create_log_record_exporter
from opentelemetry._configuration._meter_provider import _create_push_metric_exporter
from opentelemetry._configuration._propagator import create_propagator
from opentelemetry._configuration._resource import create_resource
from opentelemetry._configuration._tracer_provider import _create_span_exporter
from opentelemetry._configuration.file._loader import _validate_schema
from opentelemetry._logs import get_logger_provider
from opentelemetry.configuration import (
    ConfigurationError,
    configure_sdk,
    load_config_file,
)
from opentelemetry.exporter.otlp._proto.grpc._pygrpc.connection import Deadline
from opentelemetry.exporter.otlp.proto.grpc.exporter import Compression
from opentelemetry.metrics import get_meter_provider
from opentelemetry.propagate import get_global_textmap
from opentelemetry.sdk._logs import LoggerProvider
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SpanExportResult
from opentelemetry.trace import SpanContext, get_tracer_provider

_VALID: str = """
file_format: "1.0-rc.1"
tracer_provider:
  processors:
    - simple:
        exporter:
          console: {}
"""

_EVERY_GLOBAL: str = """
file_format: "1.0-rc.1"
tracer_provider:
  processors:
    - simple:
        exporter:
          console: {}
  tracer_configurator/development:
    default_config:
      enabled: true
    tracers:
      - name: a.scope.this.test.never.creates.*
        config:
          enabled: false
meter_provider:
  readers:
    - periodic:
        exporter:
          console: {}
        cardinality_limits:
          default: 100
  views:
    - selector:
        instrument_name: an.instrument.this.test.never.creates
      stream:
        aggregation_cardinality_limit: 100
  meter_configurator/development:
    default_config:
      enabled: true
    meters:
      - name: a.scope.this.test.never.creates.*
        config:
          enabled: false
logger_provider:
  processors:
    - simple:
        exporter:
          console: {}
  logger_configurator/development:
    default_config:
      enabled: true
    loggers:
      - name: a.scope.this.test.never.creates.*
        config:
          enabled: false
propagator:
  composite:
    - tracecontext: {}
    - baggage: {}
"""

_DASH0_DETECTORS: str = """
file_format: "1.0-rc.1"
resource:
  detection/development:
    detectors:
      - dash0_distribution:
      - dash0_kubernetes:
      - dash0_service_name:
tracer_provider:
  processors:
    - simple:
        exporter:
          console: {}
"""

_UNSET_VARIABLE: str = """
file_format: "1.0-rc.1"
tracer_provider:
  processors:
    - simple:
        exporter:
          otlp_http:
            endpoint: ${DASH0_TEST_ENDPOINT_THAT_IS_NEVER_SET}
"""

_BARE_PROPAGATORS: str = """
file_format: "1.0-rc.1"
propagator:
  composite:
    - tracecontext:
    - baggage:
"""

_BARE_DETECTORS: str = """
file_format: "1.0-rc.1"
resource:
  detection/development:
    detectors:
      - host:
      - process:
"""


_OTLP_GRPC_GZIP: str = """
file_format: "1.0-rc.1"
tracer_provider:
  processors:
    - simple:
        exporter:
          otlp_grpc:
            compression: gzip
meter_provider:
  readers:
    - periodic:
        exporter:
          otlp_grpc:
            compression: gzip
logger_provider:
  processors:
    - simple:
        exporter:
          otlp_grpc:
            compression: gzip
"""

_OTLP_HTTP_MAX_REQUEST_SIZE: str = """
file_format: "1.0"
tracer_provider:
  processors:
    - simple:
        exporter:
          otlp_http:
            max_request_size: 1048576
meter_provider:
  readers:
    - periodic:
        exporter:
          otlp_http:
            max_request_size: 1048576
logger_provider:
  processors:
    - simple:
        exporter:
          otlp_http:
            max_request_size: 1048576
"""


def test_the_public_path_resolves_to_the_private_tree() -> None:
    assert public.configure_sdk.__module__.startswith("opentelemetry._configuration")
    assert public.load_config_file.__module__.startswith("opentelemetry._configuration")


def test_the_package_does_not_depend_on_jsonschema() -> None:
    declared: list[str] = requires("dash0-opentelemetry-configuration") or []

    assert not [r for r in declared if r.lower().startswith("jsonschema")]


def test_the_validator_needs_no_third_party_import() -> None:
    source: str = Path(_generated_validator.__file__).read_text()
    imported: set[str] = {
        line.split()[1].split(".")[0]
        for line in source.splitlines()
        if line.startswith(("import ", "from "))
    }

    assert imported == {"decimal", "opentelemetry"}


def test_otlp_grpc_builds_the_pure_python_exporters_without_grpcio(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``otlp_grpc`` must not need ``grpcio``, which this distribution omits.

    The compression has to be the pure-Python client's own enum too, since a
    ``grpcio`` member would never compare equal to it and gzip would be dropped.
    """
    monkeypatch.setitem(modules, "grpc", None)
    config_file: Path = tmp_path / "otel-config.yaml"
    config_file.write_text(_OTLP_GRPC_GZIP)
    config = load_config_file(str(config_file))

    exporters = [
        _create_span_exporter(config.tracer_provider.processors[0].simple.exporter),
        _create_push_metric_exporter(
            config.meter_provider.readers[0].periodic.exporter
        ),
        _create_log_record_exporter(
            config.logger_provider.processors[0].simple.exporter
        ),
    ]

    for exporter in exporters:
        assert type(exporter).__module__.startswith(
            "opentelemetry.exporter.otlp._proto.grpc."
        )
        assert exporter._compression is Compression.Gzip
        exporter.shutdown()


def test_otlp_http_builds_the_pure_python_exporters(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The pure-Python HTTP exporters predate ``max_request_size``.

    Upstream 1.46 passes it to every ``otlp_http`` exporter, and these exporters
    raise ``TypeError`` on it, so the fork leaves it out and warns instead.
    SDK 1.46 also passes ``timeout_millis`` when a simple processor shuts its
    exporter down.
    """
    config_file: Path = tmp_path / "otel-config.yaml"
    config_file.write_text(_OTLP_HTTP_MAX_REQUEST_SIZE)
    config = load_config_file(str(config_file))

    exporters = [
        _create_span_exporter(config.tracer_provider.processors[0].simple.exporter),
        _create_push_metric_exporter(
            config.meter_provider.readers[0].periodic.exporter
        ),
        _create_log_record_exporter(
            config.logger_provider.processors[0].simple.exporter
        ),
    ]

    for exporter in exporters:
        assert type(exporter).__module__.startswith(
            "opentelemetry.exporter.otlp._proto.http."
        )
        exporter.shutdown(timeout_millis=1000)

    assert sorted(
        record.getMessage()
        for record in caplog.records
        if record.getMessage().startswith("max_request_size")
    ) == [
        f"max_request_size is not yet supported for otlp_http exporter for {signal} "
        "and will be ignored."
        for signal in ("logs", "metrics", "spans")
    ]


class _AcceptEveryExport(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        self.rfile.read(int(self.headers["Content-Length"]))
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args: object) -> None:
        pass


def test_a_zero_timeout_exports_without_a_limit(tmp_path: Path) -> None:
    """``timeout: 0`` means no limit, which the loader passes on as infinity."""
    server = HTTPServer(("127.0.0.1", 0), _AcceptEveryExport)
    Thread(target=server.serve_forever, daemon=True).start()
    config_file: Path = tmp_path / "otel-config.yaml"
    config_file.write_text(
        f"""
file_format: "1.0"
tracer_provider:
  processors:
    - simple:
        exporter:
          otlp_http:
            endpoint: http://127.0.0.1:{server.server_port}/v1/traces
            timeout: 0
"""
    )
    config = load_config_file(str(config_file))
    exporter = _create_span_exporter(
        config.tracer_provider.processors[0].simple.exporter
    )
    span = ReadableSpan(
        name="span",
        context=SpanContext(trace_id=1, span_id=1, is_remote=False),
        resource=Resource.get_empty(),
        start_time=1,
        end_time=2,
    )

    try:
        assert exporter.export([span]) is SpanExportResult.SUCCESS
    finally:
        exporter.shutdown()
        server.shutdown()


def test_a_zero_timeout_leaves_grpc_without_a_deadline(tmp_path: Path) -> None:
    """A socket rejects an infinite timeout, so the gRPC deadline drops it."""
    config_file: Path = tmp_path / "otel-config.yaml"
    config_file.write_text(
        """
file_format: "1.0"
tracer_provider:
  processors:
    - simple:
        exporter:
          otlp_grpc:
            timeout: 0
"""
    )
    config = load_config_file(str(config_file))
    exporter = _create_span_exporter(
        config.tracer_provider.processors[0].simple.exporter
    )

    assert Deadline(exporter._timeout).remaining() is None
    exporter.shutdown()


def test_a_valid_file_loads(tmp_path: Path) -> None:
    config_file: Path = tmp_path / "otel-config.yaml"
    config_file.write_text(_VALID)

    assert load_config_file(str(config_file)) is not None


def test_a_file_naming_the_dash0_detectors_loads(tmp_path: Path) -> None:
    config_file: Path = tmp_path / "otel-config.yaml"
    config_file.write_text(_DASH0_DETECTORS)

    config = load_config_file(str(config_file))

    assert len(config.resource.detection_development.detectors) == 3


def test_configure_sdk_sets_every_global_against_the_pinned_sdk(
    tmp_path: Path,
) -> None:
    """Run the vendored code against the SDK this distribution actually pins.

    The vendored tree uses SDK internals that move between releases, and the
    fork's own suite runs against whatever SDK the fork pins. This is the only
    place the two meet, so it is the only check that the package works with the
    SDK that ships. Loading a file is not enough: the provider builders are
    where the internals are touched, and ``configure_sdk`` is what calls them.
    """
    config_file: Path = tmp_path / "otel-config.yaml"
    config_file.write_text(_EVERY_GLOBAL)

    configure_sdk(load_config_file(str(config_file)))

    assert isinstance(get_tracer_provider(), TracerProvider)
    assert isinstance(get_meter_provider(), MeterProvider)
    assert isinstance(get_logger_provider(), LoggerProvider)
    assert [type(p).__name__ for p in get_global_textmap()._propagators] == [
        "TraceContextTextMapPropagator",
        "W3CBaggagePropagator",
    ]


def test_an_unset_variable_with_no_default_leaves_the_setting_null(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A reference the environment does not answer no longer fails the load.

    It substitutes an empty value, which the parser reads as null, so the
    setting falls back instead of standing the distribution down.
    """
    monkeypatch.delenv("DASH0_TEST_ENDPOINT_THAT_IS_NEVER_SET", raising=False)
    config_file: Path = tmp_path / "otel-config.yaml"
    config_file.write_text(_UNSET_VARIABLE)

    config = load_config_file(str(config_file))

    exporter = config.tracer_provider.processors[0].simple.exporter
    assert exporter.otlp_http.endpoint is None


def test_a_propagator_written_with_an_empty_value_is_installed(
    tmp_path: Path,
) -> None:
    """``- tracecontext:`` selects the propagator rather than being skipped.

    A key present with an empty value means an empty object, so a composite
    list written without ``{}`` propagates context instead of leaving the
    process with the noop propagator.
    """
    config_file: Path = tmp_path / "otel-config.yaml"
    config_file.write_text(_BARE_PROPAGATORS)

    propagator = create_propagator(load_config_file(str(config_file)).propagator)

    assert sorted(propagator.fields) == ["baggage", "traceparent", "tracestate"]


def test_a_detector_written_with_an_empty_value_runs(tmp_path: Path) -> None:
    """``- host:`` selects the detector rather than being skipped.

    The same empty-value rule as the bare propagator entry, on the path that
    widens the resource carried by every span, metric and log record.
    """
    config_file: Path = tmp_path / "otel-config.yaml"
    config_file.write_text(_BARE_DETECTORS)

    resource = create_resource(load_config_file(str(config_file)).resource)

    assert "host.arch" in resource.attributes
    assert "process.pid" in resource.attributes


def test_an_invalid_document_is_rejected_with_the_property_named() -> None:
    with pytest.raises(ConfigurationError) as caught:
        _validate_schema({"tracer_provider": {"processors": []}})

    assert "must contain ['file_format'] properties" in str(caught.value)
