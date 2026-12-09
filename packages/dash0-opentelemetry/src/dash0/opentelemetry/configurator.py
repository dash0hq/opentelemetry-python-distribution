"""SDK configurator for the Dash0 OpenTelemetry distribution.

Registered as the single ``opentelemetry_configurator`` entry point. It runs
after :class:`~dash0.opentelemetry.distro.Dash0Distro` has set the environment,
so it lets the standard OpenTelemetry SDK configurator build the providers,
exporters and Resource from that environment, then adds two Dash0 behaviors from
the Node.js distribution: an optional startup ("bootstrap") span and optional
graceful flushing on SIGTERM/SIGINT.

Before that, it picks the declarative configuration file: ``OTEL_CONFIG_FILE``
when it is set and not empty, otherwise
``/etc/opentelemetry/python/otel-config.yaml`` when that file exists, which is
where a Dash0 language package installs it. With neither, the SDK configures
itself from environment variables. An ``OTEL_CONFIG_FILE`` that names a missing
file is still honored, so the SDK reports the error instead of the distribution
silently picking another file.

Normal-exit flushing is already handled by the SDK: the tracer/meter/logger
providers register ``atexit`` shutdown hooks. The signal handling below covers
container termination, where ``atexit`` does not run by default.
"""

import signal
from logging import getLogger
from os import environ, getpid, kill

from opentelemetry import _logs, metrics, trace
from opentelemetry.sdk._configuration import _OTelSDKConfigurator
from opentelemetry.sdk.environment_variables import OTEL_CONFIG_FILE

from . import settings
from ._environment_variables import (
    DASH0_BOOTSTRAP_SPAN,
    DASH0_FLUSH_ON_SIGTERM_SIGINT,
)
from .settings import declarative_config_in_effect, evaluate_gate, is_true

_logger = getLogger(__name__)

_sdk_configuration_error = None


def sdk_configuration_error():
    """Return the exception that stopped SDK configuration, or ``None``."""
    return _sdk_configuration_error


def _shut_down_providers():
    for provider in (
        trace.get_tracer_provider(),
        metrics.get_meter_provider(),
        _logs.get_logger_provider(),
    ):
        shutdown = getattr(provider, "shutdown", None)
        if shutdown is not None:
            try:
                shutdown()
            except Exception:  # pylint: disable=broad-except
                _logger.exception("dash0: error shutting down %s", provider)


class Dash0Configurator(_OTelSDKConfigurator):
    """Configure the OpenTelemetry SDK for the Dash0 distribution."""

    def _configure(self, **kwargs):
        global _sdk_configuration_error
        enabled, reason = evaluate_gate()
        if not enabled:
            _logger.debug(
                "Dash0 distribution disabled (%s); skipping SDK configuration",
                reason,
            )
            return

        try:
            if declarative_config_in_effect() and not environ.get(OTEL_CONFIG_FILE):
                # Load the file directly rather than setting OTEL_CONFIG_FILE, so
                # child processes, including other languages' agents, never
                # inherit a path to the Python file. Imported here, as the SDK
                # does, so the environment-variable path skips the import.
                from opentelemetry.configuration import (
                    configure_sdk,
                    load_config_file,
                )

                default_config_file = settings._DEFAULT_CONFIG_FILE
                _logger.debug(
                    "dash0: %s is not set; using %s",
                    OTEL_CONFIG_FILE,
                    default_config_file,
                )
                configure_sdk(load_config_file(default_config_file))
            else:
                super()._configure(**kwargs)
        except Exception as error:  # pylint: disable=broad-except
            # The caller may re-raise into the application, so catch it here.
            # The distro reads the recorded error and loads no instrumentor.
            _sdk_configuration_error = error
            _logger.exception(
                "dash0: OpenTelemetry SDK configuration failed, no telemetry will"
                " be sent and no library will be instrumented"
            )
            # The SDK sets each global provider before it builds the next
            # exporter, so the signals set up before the failure would still
            # export. Shut them down so the message above holds.
            _shut_down_providers()
            return

        bootstrap_span_name = environ.get(DASH0_BOOTSTRAP_SPAN)
        if bootstrap_span_name:
            trace.get_tracer("dash0-python-distribution").start_span(
                bootstrap_span_name
            ).end()

        if is_true(environ.get(DASH0_FLUSH_ON_SIGTERM_SIGINT)):

            def _flush_and_reraise(signum, _frame):
                _shut_down_providers()
                # Restore the default disposition and re-raise so the process
                # terminates with the expected exit semantics.
                signal.signal(signum, signal.SIG_DFL)
                kill(getpid(), signum)

            try:
                signal.signal(signal.SIGTERM, _flush_and_reraise)
                signal.signal(signal.SIGINT, _flush_and_reraise)
            except ValueError:
                # signal handlers can only be installed from the main thread
                _logger.debug(
                    "dash0: not on main thread, SIGTERM/SIGINT flush not installed"
                )
