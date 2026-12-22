# Configuration

## Dash0-specific environment variables

| Variable | Effect |
|---|---|
| `DASH0_OTEL_COLLECTOR_BASE_URL` | **Required.** OTLP endpoint to export to. If unset, the distribution disables itself entirely and sets `OTEL_SDK_DISABLED=true`. A value that cannot be parsed can disable it too; see [Malformed endpoints](#malformed-endpoints). |
| `DASH0_DISABLE` | Set to `true` to disable the distribution entirely. The SDK becomes a no-op. |
| `DASH0_AUTOMATIC_SERVICE_NAME` | Set to `false` to opt out of detected `service.name` and `service.version`. |
| `DASH0_AWS_RESOURCE_DETECTION` | Set to `false` to turn off the `dash0_aws` resource detector, which adds the `cloud.*` attributes and more on EC2 and ECS, on both configuration paths. See [Resource detection](resource-detection.md#aws-detector-dash0_aws). |
| `DASH0_GCP_RESOURCE_DETECTION` | Set to `false` to turn off the `dash0_gcp` resource detector, which adds the `cloud.*` attributes and more on Compute Engine and Cloud Run, on both configuration paths. See [Resource detection](resource-detection.md#gcp-detector-dash0_gcp). |
| `DASH0_BOOTSTRAP_SPAN` | Name of a single span to emit once at startup. Useful for confirming the distribution is active. |
| `DASH0_FLUSH_ON_SIGTERM_SIGINT` | Set to `true` to flush all telemetry (traces, metrics, logs) on `SIGTERM` or `SIGINT` before exiting. Signal handlers can only be installed from the main thread; if the distribution is configured from a non-main thread, this setting is silently ignored. |

## Standard OpenTelemetry variables

All standard `OTEL_*` variables are honored.
The distribution sets defaults using `setdefault` and never overrides values you provide.

The following variables are relevant to the distribution's behavior:

| Variable | Default set by distro | Notes |
|---|---|---|
| `OTEL_TRACES_EXPORTER` | `otlp_proto_http` | Pure-Python OTLP/HTTP exporter. |
| `OTEL_METRICS_EXPORTER` | `otlp_proto_http` | Pure-Python OTLP/HTTP exporter. |
| `OTEL_LOGS_EXPORTER` | `otlp_proto_http` | Pure-Python OTLP/HTTP exporter. |
| `OTEL_EXPORTER_OTLP_PROTOCOL` | `http/protobuf` | Set to `grpc` for OTLP/gRPC. |
| `OTEL_TRACES_SAMPLER` | `always_on` | The SDK records and exports every span, whatever an incoming trace context says. Applied directly; the variable itself stays unset. See [Sampling](#sampling). Declarative configuration (`OTEL_CONFIG_FILE`) never reads it, and the distribution defaults the file's sampler to `always_on` instead. |
| `OTEL_PROPAGATORS` | `tracecontext,baggage,xray` | Installed directly; the variable itself stays unset. Reads and writes W3C `traceparent`, W3C `baggage`, and AWS `X-Amzn-Trace-Id`. See [Propagation](#propagation). Declarative configuration (`OTEL_CONFIG_FILE`) never reads it. |
| `OTEL_SEMCONV_STABILITY_OPT_IN` | `http,database` | The instrumentations emit the stable HTTP and database semantic conventions, so HTTP server spans carry `user_agent.original`, `http.request.method` and `http.response.status_code`, and the `http.server.request.duration` metric is in seconds. An empty value counts as unset. The distribution never changes a value you set, so set it to `default` to keep the previous conventions. A value you set replaces the default, so include `http,database` in it to keep the stable conventions, for example `http,database,gen_ai_latest_experimental`. |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | Value of `DASH0_OTEL_COLLECTOR_BASE_URL` | Derived automatically; override if needed. See [Malformed endpoints](#malformed-endpoints). |
| `OTEL_EXPORTER_OTLP_HEADERS` | — | Headers sent with every OTLP request. Required for Dash0 authentication: `Authorization=Bearer <token>,Dash0-Dataset=default`. |
| `OTEL_EXPORTER_OTLP_<SIGNAL>_PROTOCOL` | — | Per-signal protocol override (`TRACES`, `METRICS`, `LOGS`). |
| `OTEL_EXPORTER_OTLP_<SIGNAL>_ENDPOINT` | — | Per-signal endpoint override. Custom ports and explicitly set endpoints are never rewritten by the distro. For a gRPC signal, include a port. See [Malformed endpoints](#malformed-endpoints). |
| `OTEL_SERVICE_NAME` | — | Standard service name. The distro adds a fallback derived from the entrypoint when this is unset. |
| `OTEL_RESOURCE_ATTRIBUTES` | — | Additional resource attributes. The distro reads this to detect whether `service.name` is already set, and appends its own detected attributes (`telemetry.distro.*`, `k8s.pod.uid`) to it. |
| `OTEL_PYTHON_DISABLED_INSTRUMENTATIONS` | — | Comma-separated list of instrumentor entry-point names to skip (e.g. `flask,redis`). Honored by the auto-instrumentation loader. |
| `OTEL_EXPERIMENTAL_RESOURCE_DETECTORS` | — | Comma-separated resource detector names, honored by the SDK's environment-based configuration. Declarative configuration (`OTEL_CONFIG_FILE`) never reads it. |
| `OTEL_CONFIG_FILE` | `/etc/opentelemetry/python/otel-config.yaml` when that file exists | Path to a declarative SDK configuration file, which takes over from every variable above that configures providers, exporters or the resource. List the `dash0_*` detectors in the file to keep `telemetry.distro.*`, `k8s.pod.uid` and the `service.name` fallback; `dash0_aws` and `dash0_gcp` run without being named. The gate checks no endpoint variable while this file is in effect, because the SDK builds its exporters from the file and reads none of them. See [Configuration file](#configuration-file). |

## Malformed endpoints

An OTLP exporter raises while the SDK is configured when its endpoint is a value `urlparse` rejects, such as `http://[::1:4318` with its closing bracket missing, and no instrumentor loads after that.
So the distribution checks each endpoint an exporter will read, and disables itself when one cannot be parsed, naming the variable in the warning:

- `OTEL_EXPORTER_OTLP_<SIGNAL>_ENDPOINT`, for each signal that sets one and exports over OTLP. A signal whose `OTEL_<SIGNAL>_EXPORTER` is not an OTLP exporter never parses its endpoint, so the value is left alone.
- `OTEL_EXPORTER_OTLP_ENDPOINT` when set, and `DASH0_OTEL_COLLECTOR_BASE_URL` otherwise, when some signal exports over OTLP without an endpoint of its own. A parseable `OTEL_EXPORTER_OTLP_ENDPOINT` therefore supersedes a malformed base URL.

No endpoint is checked while a [configuration file](#configuration-file) is in effect, because the SDK builds its exporters from the file and reads none of these variables.

An endpoint that passes this check can still fail when the SDK is configured, such as a gRPC endpoint with a non-numeric port.
In that case the distribution logs the error, shuts down the providers the SDK had already set up and loads no instrumentor, so it sends no telemetry.
The application keeps running.

## Configuration file

At startup the distribution picks its configuration in this order:

1. The file `OTEL_CONFIG_FILE` names, when the variable is set and not empty.
2. `/etc/opentelemetry/python/otel-config.yaml`, when that file exists.
3. The environment variables above, as when no file is involved.

A Dash0 language package installs the file at that path, so a host with the package runs from it by default.
Hosts and containers without the file keep the environment-variable configuration.
When the distribution falls back to the file, it loads the file without setting `OTEL_CONFIG_FILE`.
Child processes, including ones in other languages, do not inherit a path to the Python file.

An `OTEL_CONFIG_FILE` that names a missing file is still honored.
The SDK logs that it cannot find the file and does not start, and the application keeps running without telemetry.
The distribution does not fall back to the default file in that case, because a path you set on purpose should not be silently replaced by another one.

In file mode the SDK ignores the `OTEL_*` variables in the table above unless the file interpolates them, for example `${OTEL_SERVICE_NAME:-}`.

## Sampling

When you set no sampler, the distribution uses `always_on`.
The SDK records and exports every span your application starts.
Under environment configuration, the distribution hands `always_on` to the SDK when `OTEL_TRACES_SAMPLER` is unset or empty.
It does not write the variable, so child processes keep their own default.
Under a configuration file, it sets `tracer_provider.sampler` to `always_on`.

OpenTelemetry's own default is `parentbased_always_on`.
This is the only default the distribution sets to something other than the specification's value.

`ParentBased` holds five sub-samplers, and the `root` one covers only a span with no parent.
When a parent arrives in a `traceparent` header, `remote_parent_sampled` or `remote_parent_not_sampled` makes the decision instead, and those two default to `AlwaysOn` and `AlwaysOff`.
A caller that sends a `traceparent` with the sampled flag off therefore silences every span in the service handling that request, and in every service it calls.

That caller is often outside your organization, which means your clients decide whether you get to trace your own API.
Resetting the trace context at your network boundary fixes it.
Getting that right at every entry point is harder than it sounds, so the usual result is missing traces and no obvious cause.

`always_on` takes the incoming trace context out of the decision.
Dash0 samples traces after ingestion rather than inside your process, using [Signal Control](https://dash0.com/docs/dash0/telemetry/signal-control/sample-traces), which evaluates a whole trace at once.
A sampler in your process drops a span before it ever reaches that evaluation.

Set `OTEL_TRACES_SAMPLER` yourself to override the default:

```bash
export OTEL_TRACES_SAMPLER=parentbased_traceidratio
export OTEL_TRACES_SAMPLER_ARG=0.1
```

Under a configuration file, declare `tracer_provider.sampler` instead, as described in [Sampling in a configuration file](#sampling-in-a-configuration-file).

Your application exports more spans than it would under `parentbased_always_on`, which costs CPU in the process and bandwidth to your collector.
Cut the volume with Signal Control, or with a sampling processor in a collector you run, rather than in the SDK.

Outgoing requests now carry a `traceparent` with the sampled flag set.
A downstream service still on `parentbased_always_on` will sample the traces you start.
That is `ParentBased` deferring to an incoming flag again, this time in someone else's process rather than yours.

### Sampling in a configuration file

Declarative configuration does not read `OTEL_TRACES_SAMPLER`.
When the file has a `tracer_provider` block without a `sampler`, the distribution sets the sampler to `always_on`.
This applies to a file named by `OTEL_CONFIG_FILE` and to the default file alike.
Without the distribution, the OpenTelemetry default for a file would be `parent_based` with an `always_on` root.

A file without a `tracer_provider` block gets no sampler, because it configures no tracing at all.

Declare the sampler in the file to override the default:

```yaml
tracer_provider:
  processors:
    - batch:
        exporter:
          otlp_http: {}
  sampler:
    parent_based:
      root:
        trace_id_ratio_based:
          ratio: 0.1
```

A `tracer_provider` block must contain `processors`.
Add the `sampler` key to the block you already have rather than writing one that holds only a sampler.

## Propagation

When `OTEL_PROPAGATORS` is unset or empty, the distribution installs the `tracecontext,baggage,xray` propagators.
It does not write the variable, so child processes, which may not know `xray`, keep their own default.
OpenTelemetry's own default is `tracecontext,baggage`.
The added `xray` propagator reads and writes the `X-Amzn-Trace-Id` header, so a trace stays whole when it passes through an AWS load balancer or a service instrumented with X-Ray.

Outgoing requests carry both `traceparent` and `X-Amzn-Trace-Id`, each with the current span as the parent.
On an incoming request the propagators run in order, and a later one that finds a valid context replaces an earlier one.
When both headers are present and the X-Ray header has a `Parent`, the X-Ray context wins.

An Application Load Balancer adds `X-Amzn-Trace-Id` with only a `Root` when a request arrives without one.
That header has no parent span, so the `xray` propagator ignores it and the `traceparent` context is kept.
Fields such as `Self` that a load balancer adds to an existing header are ignored.

Set `OTEL_PROPAGATORS` yourself to override the default:

```bash
export OTEL_PROPAGATORS=tracecontext,baggage
```

Declarative configuration does not read `OTEL_PROPAGATORS`.
When `OTEL_CONFIG_FILE` is set, the `propagator` section of the file decides, and a file without one propagates nothing.
Declare the propagators in the file to get the same behavior:

```yaml
propagator:
  composite:
    - tracecontext: {}
    - baggage: {}
    - xray: {}
```

## Disabling the distribution

If you need to disable the distribution entirely without removing it:

```bash
export DASH0_DISABLE=true
opentelemetry-instrument python app.py
```

The SDK becomes a no-op and no instrumentation or export occurs.

## Setting a service name

The distribution uses the following priority order for `service.name`:

1. `OTEL_SERVICE_NAME` (you set it explicitly)
2. `service.name` from `OTEL_RESOURCE_ATTRIBUTES`
3. `Name` from the installed distribution the process was started from
4. `[project].name` from the nearest `pyproject.toml`, walking up from the entrypoint script
5. Name derived from the entrypoint script basename (e.g., `app.py` → `app`)

Steps 3 and 4 also set `service.version`.
Steps 2 through 5 are suppressed when `DASH0_AUTOMATIC_SERVICE_NAME=false`.
See `docs/resource-detection.md` for how a distribution is identified and where the `pyproject.toml` walk stops.

To disable detection and keep `service.name` unset when you have not provided one:

```bash
export DASH0_AUTOMATIC_SERVICE_NAME=false
```
