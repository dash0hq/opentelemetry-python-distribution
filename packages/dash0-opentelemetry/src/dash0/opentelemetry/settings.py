"""Enablement gate for the Dash0 distribution.

Mirrors the two hard gates the Node.js distribution checks before doing
anything: an explicit kill switch, and a required collector endpoint.
"""

from os import environ
from os.path import isfile
from urllib.parse import urlparse

from opentelemetry.sdk.environment_variables import OTEL_CONFIG_FILE

from ._environment_variables import (
    DASH0_AWS_RESOURCE_DETECTION,
    DASH0_DISABLE,
    DASH0_GCP_RESOURCE_DETECTION,
    DASH0_OTEL_COLLECTOR_BASE_URL,
    OTEL_EXPORTER_OTLP_ENDPOINT,
    OTEL_EXPORTER_OTLP_LOGS_ENDPOINT,
    OTEL_EXPORTER_OTLP_METRICS_ENDPOINT,
    OTEL_EXPORTER_OTLP_TRACES_ENDPOINT,
    OTEL_LOGS_EXPORTER,
    OTEL_METRICS_EXPORTER,
    OTEL_TRACES_EXPORTER,
)

_PER_SIGNAL_ENDPOINTS = (
    (OTEL_TRACES_EXPORTER, OTEL_EXPORTER_OTLP_TRACES_ENDPOINT),
    (OTEL_METRICS_EXPORTER, OTEL_EXPORTER_OTLP_METRICS_ENDPOINT),
    (OTEL_LOGS_EXPORTER, OTEL_EXPORTER_OTLP_LOGS_ENDPOINT),
)

_OTLP_EXPORTER_NAMES = frozenset({"otlp", "otlp_proto_grpc", "otlp_proto_http"})

_DEFAULT_CONFIG_FILE = "/etc/opentelemetry/python/otel-config.yaml"


def is_true(value):
    return value is not None and value.strip().lower() == "true"


def is_false(value):
    return value is not None and value.strip().lower() == "false"


def detection_enabled(opt_out_variable):
    """Return whether a cloud detector runs: unless its opt-out is ``false``."""
    return not is_false(environ.get(opt_out_variable))


def aws_detection_enabled():
    """Return whether ``dash0_aws`` runs: unless the opt-out is ``false``."""
    return detection_enabled(DASH0_AWS_RESOURCE_DETECTION)


def gcp_detection_enabled():
    """Return whether ``dash0_gcp`` runs: unless the opt-out is ``false``."""
    return detection_enabled(DASH0_GCP_RESOURCE_DETECTION)


def declarative_config_in_effect():
    """Whether the SDK configures itself from a declarative configuration file.

    That is the case when ``OTEL_CONFIG_FILE`` is set and not empty, or when
    the default file exists.
    """
    return bool(environ.get(OTEL_CONFIG_FILE)) or isfile(_DEFAULT_CONFIG_FILE)


def evaluate_gate():
    """Return ``(enabled, reason)``.

    ``reason`` is a human-readable explanation when disabled, else ``None``.

    Whitespace around the collector base URL is ignored, and a value holding
    only whitespace counts as unset.

    Besides the kill switch and the required base URL, the gate checks that
    every endpoint the SDK will export to parses, and counts one ``urlparse``
    rejects as no endpoint at all:

    - A per-signal ``OTEL_EXPORTER_OTLP_<SIGNAL>_ENDPOINT`` is checked when
      that signal exports over OTLP. A signal with another exporter never
      parses its endpoint, so it is skipped.
    - The shared endpoint, ``OTEL_EXPORTER_OTLP_ENDPOINT`` when set and the
      base URL otherwise, is checked only when some signal exports over OTLP
      without an endpoint of its own.
    - No endpoint is checked under declarative configuration, which builds its
      exporters from the file and reads none of these variables.
    """
    if is_true(environ.get(DASH0_DISABLE)):
        return False, f"{DASH0_DISABLE} is set to true"
    base_url = environ.get(DASH0_OTEL_COLLECTOR_BASE_URL, "").strip()
    if not base_url:
        return False, f"{DASH0_OTEL_COLLECTOR_BASE_URL} is not set"
    if declarative_config_in_effect():
        return True, None
    override = environ.get(OTEL_EXPORTER_OTLP_ENDPOINT)
    shared_variable = (
        OTEL_EXPORTER_OTLP_ENDPOINT if override else DASH0_OTEL_COLLECTOR_BASE_URL
    )
    endpoints = []
    signals_on_the_shared_endpoint = 0
    for exporter_variable, endpoint_variable in _PER_SIGNAL_ENDPOINTS:
        selected = environ.get(exporter_variable)
        if selected is not None and not any(
            name.strip() in _OTLP_EXPORTER_NAMES for name in selected.split(",")
        ):
            continue
        endpoint = environ.get(endpoint_variable)
        if endpoint:
            endpoints.append((endpoint_variable, endpoint))
        else:
            signals_on_the_shared_endpoint += 1
    if signals_on_the_shared_endpoint:
        endpoints.insert(0, (shared_variable, override or base_url))
    for variable, endpoint in endpoints:
        try:
            urlparse(endpoint)
        except ValueError as error:
            return False, f"{variable} cannot be parsed: {error}"
    return True, None
