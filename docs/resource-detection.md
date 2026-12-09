# Resource detection

The distribution ships three resource detectors registered as standard OpenTelemetry entry points.
They are activated automatically when the distribution runs and can also be referenced explicitly via `OTEL_EXPERIMENTAL_RESOURCE_DETECTORS`.

## Distribution detector (`dash0_distribution`)

Adds metadata identifying the Dash0 distribution:

| Attribute | Value |
|---|---|
| `telemetry.distro.name` | `dash0-python` |
| `telemetry.distro.version` | Current distribution version |

This attribute appears on every span, metric, and log record exported by the distribution.
It lets you filter telemetry by the distribution version in Dash0.

## Kubernetes detector (`dash0_kubernetes`)

Detects the Kubernetes pod UID when running inside a Kubernetes pod:

| Attribute | Value |
|---|---|
| `k8s.pod.uid` | UUID of the current pod |

**Detection method.** The detector first confirms it is running inside a Kubernetes pod by inspecting `/etc/hosts`.
It then extracts the pod UID from the cgroup filesystem:

- cgroup v1: reads `/proc/self/mountinfo` and extracts the pod UID from the kubepods hierarchy.
- cgroup v2: reads `/proc/self/cgroup` and parses the pod UID from the cgroup path.

cgroup v1 is tried first; cgroup v2 is the fallback.

Both standard cgroup path formats and Kubernetes slice naming conventions are handled.

`/etc/hosts`, `/proc/self/mountinfo` and `/proc/self/cgroup` are all decoded with `errors="replace"`, so a byte that is not valid UTF-8 no longer stops detection.
A path segment is accepted as a pod UID only when it is a lowercase hyphenated UUID, or the 32 hexadecimal characters the kubelet assigns to a static pod whose manifest carries no `metadata.uid`.
Any other segment is skipped and the search carries on.

The first accepted pod UID in the file wins, and the detector has no way to tell which pod it belongs to.
A container that can see other pods' mounts, such as a DaemonSet that mounts `/var/lib/kubelet`, can therefore report another pod's UID.

If the detector cannot confirm it is inside a Kubernetes pod, or cannot extract the pod UID, it returns an empty resource without failing.
It also returns an empty resource when detection raises, and logs the error.

**Other `k8s.*` attributes** — such as `k8s.namespace.name`, `k8s.node.name`, `k8s.deployment.name`, and similar — cannot be read from the cgroup filesystem and are not set by this detector.
They require access to the Kubernetes API and should be added via the [OpenTelemetry Collector's `k8sattributesprocessor`](https://opentelemetry.io/docs/kubernetes/collector/components/#kubernetes-attributes-processor).
The [Dash0 Operator](https://www.dash0.com/changelog/automatic-kubernetes-resource-detection) handles this automatically for workloads it manages.
See the [OpenTelemetry Kubernetes attributes best practices](https://www.dash0.com/guides/opentelemetry-kubernetes-attributes-best-practices) guide for a full picture of how to enrich telemetry with Kubernetes metadata.

## Service name detector (`dash0_service_name`)

Sets `service.name` and `service.version` when they have not been provided explicitly:

| Attribute | Value |
|---|---|
| `service.name` | Derived from `OTEL_SERVICE_NAME`, `OTEL_RESOURCE_ATTRIBUTES`, installed package metadata, `pyproject.toml`, or entrypoint basename |
| `service.version` | The version of the installed distribution or the `pyproject.toml` that supplied the name |
| `service.instance.id` | Stable per-process UUID |

**Priority order for `service.name`:**

1. `OTEL_SERVICE_NAME` environment variable.
2. `service.name` key in `OTEL_RESOURCE_ATTRIBUTES`.
3. `Name` from the installed distribution the process was started from.
4. `[project].name` from the nearest `pyproject.toml`.
5. Basename of the entrypoint script (e.g., `app.py` → `app`), or the module name for `python -m package`.

With a configuration file that reads `OTEL_RESOURCE_ATTRIBUTES` through `attributes_list`, steps 1 and 2 swap places, because attributes set in the file take precedence over every detector.
See [Using detectors explicitly](#using-detectors-explicitly).

Steps 3 and 4 also supply `service.version`, from `Version` and `[project].version`.
Steps 1, 2 and 5 do not.
No version is ever invented, because an absent version is more useful than a wrong one.
Steps 3 and 5 both decline to name a generic runner, so a process launched by one can finish with no detected name at all.
When a step cannot read the metadata it needs, the error is logged and the detector reports `service.instance.id` alone, leaving `service.name` and `service.version` unset.
One case that reaches this is a non-UTF-8 byte in the `.dist-info/METADATA` or `entry_points.txt` of any installed package.
A `.py`, `.pyw` or `.exe` suffix comes off the basename before step 5 reports it and before the runner check reads it.
A console script installed on Windows as `uvicorn.exe` is therefore recognised as the runner `uvicorn`.

Step 4 moves ahead of step 3 when the console script that started the process carries a name different from the distribution that declared it.
`circus` declares `circusd` and `pyramid` declares `pserve`, which is the shape of a launcher rather than of an application.
An application packaged from its own `pyproject.toml` usually declares a script named after itself, so the two names agree and step 3 keeps its place.
The installed distribution still supplies the name when no `pyproject.toml` above the script names a project, which is the usual case in a deployed container.
The reordering covers the console-script route only.
A top-level package name differs from its distribution name too often for the same comparison to carry any signal on the `python -m package` route.

**How the installed distribution is identified.**
A process started by a console script is owned by the distribution that declared that script, which is the common shape of a `pip install .` deployment.
A process started with `python -m package` is owned by the distribution that installed the top-level package, resolved through `importlib.metadata.packages_distributions`.
That package name is read from `sys.orig_argv`, because detection runs at interpreter startup, before `runpy` has built `__main__` or rewritten `sys.argv`.
At that point `__main__.__package__` is still `None` and `sys.argv` is `['-m']`, so neither can supply it.
A process started as a plain script, such as `python app.py`, is owned by no distribution and falls through to the next step.

Reading installed metadata rather than source is what Java's Spring Boot starter does with `build-info.properties` and what the Node.js detector does with `package.json`.
A deployed container often ships no `pyproject.toml`, and `.dist-info/METADATA` is derived from `pyproject.toml` at build time anyway.

**How `pyproject.toml` is found.**
The walk starts at the directory holding the entrypoint script, not the working directory, because `python path/to/app.py` can be run from anywhere.
It stops at a `.git` directory or at the filesystem root, so a monorepo yields the project that owns the entrypoint rather than the one at the top of the checkout.
This step needs `tomllib` and is therefore skipped on Python 3.10, which predates it.
`tomli` is deliberately not taken as a dependency.

**Generic runners are skipped.**
A console script such as `gunicorn`, `uvicorn`, `celery` or `flask` launches someone else's application, so its name describes the launcher and its version describes the launcher's release.
Running `gunicorn myapp:app` therefore does not report `service.name=gunicorn`, and never reports `gunicorn`'s version as `service.version`.
`fastapi`, `streamlit`, `scrapy`, `airflow`, `uwsgi`, `chalice`, `pserve`, `twistd`, `dagster` and `prefect` are skipped for the same reason, since each one loads and runs the customer's own code in its own process.
`mlflow` is deliberately not skipped: it runs projects and models in child processes, and `mlflow server` serves MLflow's own API, so a process named `mlflow` really is MLflow.
A runner started as a module is skipped too, so `python -m gunicorn` and `python -m flask run` behave the same way, matched on the top-level package so that `python -m flask.cli` is also covered.
Detection falls through to `pyproject.toml`, which still finds the application when the virtual environment sits inside the project directory.
When that finds nothing either, no name is reported and the SDK's own default stands, `unknown_service:<executable>` such as `unknown_service:python3`, because an honest absence is easier to act on than a name that every deployment shares.
The Dash0 Ruby distribution skips `puma`, `unicorn` and `sidekiq` for the same reason, so the two distributions behave alike.
Set `OTEL_SERVICE_NAME` for those deployments.

The detection chain ensures that every process has a human-readable `service.name` even in injection scenarios where no explicit name has been configured.
To disable all of it, set `DASH0_AUTOMATIC_SERVICE_NAME=false`.

This detector also wraps the upstream `service` detector, so there is no need to list both `service` and `dash0_service_name` in `OTEL_EXPERIMENTAL_RESOURCE_DETECTORS`.

## Using detectors explicitly

**You normally do not need this.**
In the default execution path (`opentelemetry-instrument`), the distro injects `telemetry.distro.*`, `k8s.pod.uid`, and the service name fallback into `OTEL_RESOURCE_ATTRIBUTES` and `OTEL_SERVICE_NAME` before the SDK initializes.
The SDK's built-in `OTELResourceDetector` picks those up automatically.
No explicit detector configuration is required.

**When you do need it: `OTEL_CONFIG_FILE`.**
The experimental declarative SDK configuration (`OTEL_CONFIG_FILE`) runs only the detectors your config file lists, and it does not read `OTEL_RESOURCE_ATTRIBUTES` or `OTEL_SERVICE_NAME` by itself.
It does substitute environment variables, so you can still feed both in by naming them explicitly.
The distro adds nothing to that file, so name the detectors yourself to keep `telemetry.distro.*`, `k8s.pod.uid` and the `service.name` fallback:

```yaml
file_format: "1.0"
propagator:
  composite:
    - tracecontext: {}
    - baggage: {}
resource:
  attributes_list: ${OTEL_RESOURCE_ATTRIBUTES:-}
  detection/development:
    detectors:
      - dash0_distribution: {}
      - dash0_kubernetes: {}
      - dash0_service_name: {}
```

The `attributes_list` line is optional and shown because it is how `OTEL_RESOURCE_ATTRIBUTES` reaches a config file.
An unset `OTEL_RESOURCE_ATTRIBUTES` yields no attributes, because an unset variable substitutes an empty value that the parser reads as null.
The `:-` suffix spells that out and is the place to put a non-empty default.
Values under `resource.attributes` override anything `attributes_list` sets.

Declare the `propagator` block even though the schema allows omitting it.
A file without it installs a noop propagator, so no trace context is read from incoming requests or written to outgoing ones, and traces break at every service boundary.

Besides the three `dash0_*` detectors, a file can name the upstream ones:

| Detector | Attributes |
|---|---|
| `host` | `host.*` and `os.*` attributes, such as `host.name` and `os.type` |
| `os` | `os.*` attributes |
| `process` | `process.*` attributes |
| `service` | `service.instance.id`, and `service.name` from `OTEL_SERVICE_NAME` |

`dash0_service_name` already includes `service`, so a file that lists it does not need `service` as well.
`host` already includes `os`, so a file that lists it does not need `os` as well.
The distribution has no `container` detector, so `container.id` is not reported in either mode.

The file above names only the `dash0_*` detectors, so it reports the same resource as the default execution path: `telemetry.distro.*`, `k8s.pod.uid` in Kubernetes, `service.instance.id` and the service name, but no `host.*`, `os.*`, `process.*` or `container.id`.
Only `telemetry.auto.version` is missing, which the default execution path reports.

Each detector is independent, so list only the ones you want.
Attributes you declare under `resource.attributes` take precedence over anything a detector reports.
The Python, Ruby and JavaScript distributions handle the `dash0_*` detectors the same way, though the complete resource still differs between them because the SDKs ship different built-in detectors.

`OTEL_EXPERIMENTAL_RESOURCE_DETECTORS` has no effect here.
Declarative configuration never reads it, so setting it alongside `OTEL_CONFIG_FILE` changes nothing.

**What `OTEL_EXPERIMENTAL_RESOURCE_DETECTORS` does to the default detectors.**
This applies to the `opentelemetry-instrument` path, not the `OTEL_CONFIG_FILE` one.
The SDK always appends `service_instance` and `otel` (the `OTELResourceDetector`) to whatever you list.
You do not need to add them yourself, and you cannot remove them by omitting them.
