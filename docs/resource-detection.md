# Resource detection

The distribution ships six resource detectors registered as standard OpenTelemetry entry points.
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
Step 5 and the runner check drop a `.py`, `.pyw` or `.exe` suffix from the basename.
So a console script installed on Windows as `uvicorn.exe` is recognised as the runner `uvicorn`.
Step 3 drops `.exe` too, because `pip` installs the console script as `uvicorn.exe` but its `console_scripts` entry point is named `uvicorn`.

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
`fastapi`, `quart`, `litestar`, `sanic`, `gradio`, `streamlit`, `scrapy`, `uwsgi`, `chalice`, `pserve`, `twist` and `twistd` are skipped for the same reason, since each one runs the customer's code in its own process.
`airflow`, `apache-airflow`, `dagster` and `prefect` are not skipped, because commands such as `airflow scheduler`, `airflow api-server` and `prefect server start` are the product itself.
On the official Airflow Helm chart every component, task pods included, runs as `airflow <subcommand>`, so skipping `airflow` would report a whole Airflow install as `unknown_service:<executable>`.
`mlflow` is not skipped, because no `mlflow` subcommand runs the customer's code in the `mlflow` process.
`mlflow run` and `mlflow models serve` start child processes, and `mlflow server` serves MLflow's own API.
The versioned scripts that `pip` and the interpreter install, such as `pip3.12` and `python3.12`, are skipped as well.
A runner started as a module is skipped too, so `python -m gunicorn` and `python -m flask run` behave the same way, matched on the top-level package so that `python -m flask.cli` is also covered.
Detection falls through to `pyproject.toml`, which still finds the application when the virtual environment sits inside the project directory.
When that finds nothing either, no name is reported and the SDK's own default stands, `unknown_service:<executable>` such as `unknown_service:python3`, because an honest absence is easier to act on than a name that every deployment shares.
The Dash0 Ruby distribution skips `puma`, `unicorn` and `sidekiq` for the same reason, so the two distributions behave alike.
Set `OTEL_SERVICE_NAME` for those deployments.

The detection chain ensures that every process has a human-readable `service.name` even in injection scenarios where no explicit name has been configured.
To disable all of it, set `DASH0_AUTOMATIC_SERVICE_NAME=false`.

This detector also wraps the upstream `service` detector, so there is no need to list both `service` and `dash0_service_name` in `OTEL_EXPERIMENTAL_RESOURCE_DETECTORS`.

## AWS detector (`dash0_aws`)

Adds the attributes that describe the AWS platform the application runs on.
It runs by default on both configuration paths, without being named in `OTEL_EXPERIMENTAL_RESOURCE_DETECTORS` or a configuration file.

The detector decides where it runs from local files and environment variables only, and checks in this order:

1. **Kubernetes**: the first line of `/etc/hosts` starts with the kubelet's `# Kubernetes-managed hosts file` header, or `KUBERNETES_SERVICE_HOST` is set.
   The detector adds nothing, because the Dash0 operator sets the AWS attributes on EKS.
2. **Lambda**: `AWS_LAMBDA_FUNCTION_NAME` is set.
   The detector adds nothing.
3. **ECS**: `ECS_CONTAINER_METADATA_URI_V4` is set.
   The detector calls the task metadata endpoint.
4. **EC2**: `/sys/class/dmi/id/sys_vendor` is `Amazon EC2`, or, on older Xen instance types, `Xen` with a `bios_version` ending in `.amazon` or a `/sys/hypervisor/uuid` starting with `ec2`.
   The detector reads the DMI files and `/run/cloud-init/instance-data.json`, and asks the instance metadata service (IMDSv2) only for what those files lack.

Anywhere else, the detector adds nothing and makes no network call.

| Attribute | EC2 | ECS |
|---|---|---|
| `cloud.provider` | `aws` | `aws` |
| `cloud.platform` | `aws_ec2` | `aws_ecs` |
| `cloud.region`, `cloud.availability_zone`, `cloud.account.id` | Yes | Yes |
| `cloud.resource_id` | The instance ARN | The container ARN |
| `host.id`, `host.type` | The instance ID and type | The container instance's, on ECS on EC2 only |
| `host.image.id` | Yes | No |
| `host.name` | The instance's hostname, also in a container | No |
| `aws.ecs.cluster.arn`, `aws.ecs.container.arn`, `aws.ecs.launchtype`, `aws.ecs.task.arn`, `aws.ecs.task.family`, `aws.ecs.task.id`, `aws.ecs.task.revision` | No | Yes |
| `aws.ecs.service.name` | No | For a task that a service launched |
| `container.id`, `container.name`, `container.image.id`, `container.image.name`, `container.image.tags` | No | Yes |
| `aws.log.group.names`, `aws.log.group.arns`, `aws.log.stream.names`, `aws.log.stream.arns` | No | With the `awslogs` log driver |

**Startup cost.** Detection runs synchronously while the SDK starts.
The ECS calls and the IMDS calls each give up after one second, without retries.
In a container on EC2, `/run/cloud-init` is usually not visible, so the region, availability zone, account, image and hostname come from IMDS.
If IMDS does not answer, for example from a bridge-mode container at a hop limit of 1, only the attributes from the DMI files are set, and startup waits for the full second.
With `AWS_EC2_METADATA_DISABLED=true`, the detector does not call IMDS.
`AWS_EC2_METADATA_SERVICE_ENDPOINT` replaces the IMDS address.

**Precedence.** The detector runs after every other detector, so `host.id` is the instance ID rather than the machine ID the `host` detector reports.
Attributes set with `OTEL_RESOURCE_ATTRIBUTES`, or under `resource.attributes` and `resource.attributes_list` in a configuration file, take precedence over it.

**Upstream AWS detectors.** If you install `opentelemetry-sdk-extension-aws` and name `aws_ec2`, `aws_ecs` or `aws_eks` in `OTEL_EXPERIMENTAL_RESOURCE_DETECTORS` or a configuration file, the distribution uses `dash0_aws` in their place and logs a warning for each.
`aws_lambda` and `aws_elastic_beanstalk` stay.
On Elastic Beanstalk, `dash0_aws` runs after the Beanstalk detector, so `cloud.platform` is `aws_ec2`, and the Beanstalk `service.*` attributes stay.

**Turning it off.** Set `DASH0_AWS_RESOURCE_DETECTION=false`.
The upstream AWS detectors then run as configured.
The variable also wins over a configuration file or an `OTEL_EXPERIMENTAL_RESOURCE_DETECTORS` value that names `dash0_aws`: the distribution drops that entry and logs a warning.

If detection fails, the detector leaves out the attributes it would have given and logs the error at debug level.

## GCP detector (`dash0_gcp`)

Adds the attributes that describe the Google Cloud platform the application runs on.
It runs by default on both configuration paths, without being named in `OTEL_EXPERIMENTAL_RESOURCE_DETECTORS` or a configuration file.

The detector decides where it runs from local files and environment variables only, and checks in this order:

1. **Kubernetes**: the first line of `/etc/hosts` starts with the kubelet's `# Kubernetes-managed hosts file` header, or `KUBERNETES_SERVICE_HOST` is set.
   The detector adds nothing, because the Dash0 operator sets the GCP attributes on GKE.
2. **Cloud Functions (1st gen), App Engine, and Cloud Run worker pools and instances**: `FUNCTION_TARGET` is set without `K_CONFIGURATION`, `GAE_SERVICE` is set, `CLOUD_RUN_WORKER_POOL` is set, or `CLOUD_RUN_INSTANCE` is set.
   The detector adds nothing.
3. **Cloud Run job**: `CLOUD_RUN_JOB` is set.
4. **Cloud Run service**: `K_SERVICE` and `K_CONFIGURATION` are set.
   This includes Cloud Run functions, however they were deployed.
5. **Compute Engine**: `/sys/class/dmi/id/product_name` starts with `Google`.
   This includes a container on a VM.
   Windows has no such file, so on a Windows VM the detector adds nothing.

Anywhere else, the detector adds nothing and makes no network call.
For checks 3 to 5, it then asks the metadata server for the project ID and the attributes below.

| Attribute | Compute Engine | Cloud Run service | Cloud Run job |
|---|---|---|---|
| `cloud.provider` | `gcp` | `gcp` | `gcp` |
| `cloud.platform` | `gcp_compute_engine` | `gcp_cloud_run` | `gcp_cloud_run` |
| `cloud.account.id` | The project ID | The project ID | The project ID |
| `cloud.region` | Yes | Yes | Yes |
| `cloud.availability_zone` | Yes | No | No |
| `cloud.resource_id` | `//compute.googleapis.com/projects/<project>/zones/<zone>/instances/<name>` | `//run.googleapis.com/projects/<project>/locations/<region>/services/<service>` | `//run.googleapis.com/projects/<project>/locations/<region>/jobs/<job>` |
| `host.id`, `host.name`, `host.type`, `host.image.name` | The instance ID, name, machine type and image | No | No |
| `gcp.gce.instance.name`, `gcp.gce.instance.hostname` | Yes | No | No |
| `gcp.gce.instance_group_manager.name`, and `.zone` or `.region` | In a managed instance group | No | No |
| `faas.name` | No | `K_SERVICE` | `CLOUD_RUN_JOB` |
| `faas.version` | No | `K_REVISION` | No |
| `faas.instance` | No | The instance ID | The instance ID |
| `gcp.cloud_run.job.execution`, `gcp.cloud_run.job.task_index` | No | No | `CLOUD_RUN_EXECUTION`, and `CLOUD_RUN_TASK_INDEX` as an integer |

**Startup cost.** Detection runs synchronously while the SDK starts.
On Compute Engine and Cloud Run, the detector sends one request per attribute to the metadata server, all at once, and gives up after one second, without retries.
Each request usually takes a few milliseconds.
It calls `169.254.169.254` rather than `metadata.google.internal`, so it never waits for DNS.
`GCE_METADATA_HOST` replaces that address.
If the metadata server does not answer, only the attributes from the environment are set.
Off GCP, the detector reads a few files and makes no network call.

**Precedence.** The detector runs after every other detector, so on Compute Engine `host.id` is the instance ID rather than the machine ID the `host` detector reports.
Attributes set with `OTEL_RESOURCE_ATTRIBUTES`, or under `resource.attributes` and `resource.attributes_list` in a configuration file, take precedence over it.
`dash0_gcp` and `dash0_aws` can both be on, because their checks never match on the same machine.

**Upstream GCP detectors.** If you install `opentelemetry-resourcedetector-gcp` and name `gcp` or `gcp_resource_detector` in `OTEL_EXPERIMENTAL_RESOURCE_DETECTORS` or a configuration file, the distribution uses `dash0_gcp` in their place and logs a warning for each.
On Cloud Functions (1st gen), App Engine, and Cloud Run worker pools and instances, they stay, because `dash0_gcp` adds nothing there.

**Turning it off.** Set `DASH0_GCP_RESOURCE_DETECTION=false`.
The upstream GCP detectors then run as configured.
The variable also wins over a configuration file or an `OTEL_EXPERIMENTAL_RESOURCE_DETECTORS` value that names `dash0_gcp`: the distribution drops that entry and logs a warning.

If detection fails, the detector leaves out the attributes it would have given and logs the error at debug level.

## Using detectors explicitly

**You normally do not need this.**
In the default execution path (`opentelemetry-instrument`), the distro injects `telemetry.distro.*`, `k8s.pod.uid`, and the service name fallback into `OTEL_RESOURCE_ATTRIBUTES` and `OTEL_SERVICE_NAME` before the SDK initializes.
The SDK's built-in `OTELResourceDetector` picks those up automatically.
No explicit detector configuration is required.

**When you do need it: `OTEL_CONFIG_FILE`.**
The experimental declarative SDK configuration (`OTEL_CONFIG_FILE`) runs only the detectors your config file lists, and it does not read `OTEL_RESOURCE_ATTRIBUTES` or `OTEL_SERVICE_NAME` by itself.
It does substitute environment variables, so you can still feed both in by naming them explicitly.
Apart from `dash0_aws` and `dash0_gcp`, which run without being named, the distro adds nothing to that file, so name the detectors yourself to keep `telemetry.distro.*`, `k8s.pod.uid` and the `service.name` fallback:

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

Besides the `dash0_*` detectors, a file can name the upstream ones:

| Detector | Attributes |
|---|---|
| `host` | `host.*` and `os.*` attributes, such as `host.name` and `os.type` |
| `os` | `os.*` attributes |
| `process` | `process.*` attributes |
| `service` | `service.instance.id`, and `service.name` from `OTEL_SERVICE_NAME` |

`dash0_service_name` already includes `service`, so a file that lists it does not need `service` as well.
`host` already includes `os`, so a file that lists it does not need `os` as well.
The distribution has no `container` detector, so `container.id` is not reported in either mode.

The file above names only the `dash0_*` detectors, so it reports the same resource as the default execution path: `telemetry.distro.*`, `k8s.pod.uid` in Kubernetes, `service.instance.id`, the service name and the AWS and GCP attributes, but no `os.*` or `process.*` attributes, `host.*` attributes only on EC2, ECS on EC2 and Compute Engine, and `container.*` attributes only on ECS.
Only `telemetry.auto.version` is missing, which the default execution path reports.

Each detector is independent, so list only the ones you want.
Attributes you declare under `resource.attributes` take precedence over anything a detector reports.
A detector whose package is not installed is skipped with a warning, and the rest of the file still applies.
This happens with `container` unless you install `opentelemetry-resource-detector-containerid`, a package this distribution does not ship.
A detector that raises while it is created or inside `detect()` is logged and skipped too.
The specification asks the SDK to propagate that error, and the distribution does not on purpose, because losing one detector costs less than losing all telemetry.
The Python, Ruby and JavaScript distributions handle the `dash0_*` detectors the same way, though the complete resource still differs between them because the SDKs ship different built-in detectors.

`OTEL_EXPERIMENTAL_RESOURCE_DETECTORS` has no effect here.
Declarative configuration never reads it, so setting it alongside `OTEL_CONFIG_FILE` changes nothing.

**What `OTEL_EXPERIMENTAL_RESOURCE_DETECTORS` does to the default detectors.**
This applies to the `opentelemetry-instrument` path, not the `OTEL_CONFIG_FILE` one.
The SDK always appends `service_instance` and `otel` (the `OTELResourceDetector`) to whatever you list.
You do not need to add them yourself, and you cannot remove them by omitting them.
On ECS and EC2, the distribution adds `dash0_aws`, and on Compute Engine and Cloud Run `dash0_gcp`, while the SDK builds its resource, after the detectors you list and before `otel`.
It leaves the variable as you set it, so child processes inherit your value.
