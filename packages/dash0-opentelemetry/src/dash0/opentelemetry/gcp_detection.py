"""GCP resource detection for the ``dash0_gcp`` detector.

:func:`gcp_platform` decides the platform from local state only, files and
environment variables, in this order, and stops at the first match:

1. Kubernetes: add nothing, the Dash0 operator sets the attributes.
2. Cloud Functions (1st gen), App Engine, Cloud Run worker pools and
   instances: add nothing, and leave the upstream GCP detector as configured.
3. Cloud Run job.
4. Cloud Run service, which includes Cloud Run functions.
5. Compute Engine: the DMI product name starts with ``Google``.

No network call happens before the platform is known. Cloud Run and Compute
Engine then need the metadata server for the project ID and the rest. Every
input is injected: a filesystem root, an environment and a metadata client, so
tests run against the shared fixtures without touching the machine.
"""

import re

from .cloud_detection import is_kubernetes, non_empty, read_file

KUBERNETES = "kubernetes"
OUT_OF_SCOPE = "out_of_scope"
CLOUD_RUN_JOB = "cloud_run_job"
CLOUD_RUN_SERVICE = "cloud_run_service"
COMPUTE_ENGINE = "compute_engine"

DETECTED_PLATFORMS = frozenset({CLOUD_RUN_JOB, CLOUD_RUN_SERVICE, COMPUTE_ENGINE})
"""The platforms :func:`detect_gcp` adds attributes for."""

_CLOUD_PROVIDER = "cloud.provider"
_CLOUD_PLATFORM = "cloud.platform"
_CLOUD_REGION = "cloud.region"
_CLOUD_AVAILABILITY_ZONE = "cloud.availability_zone"
_CLOUD_ACCOUNT_ID = "cloud.account.id"
_CLOUD_RESOURCE_ID = "cloud.resource_id"
_HOST_ID = "host.id"
_HOST_NAME = "host.name"
_HOST_TYPE = "host.type"
_HOST_IMAGE_NAME = "host.image.name"
_FAAS_NAME = "faas.name"
_FAAS_VERSION = "faas.version"
_FAAS_INSTANCE = "faas.instance"
_GCP_CLOUD_RUN_JOB_EXECUTION = "gcp.cloud_run.job.execution"
_GCP_CLOUD_RUN_JOB_TASK_INDEX = "gcp.cloud_run.job.task_index"
_GCP_GCE_INSTANCE_NAME = "gcp.gce.instance.name"
_GCP_GCE_INSTANCE_HOSTNAME = "gcp.gce.instance.hostname"
_GCP_GCE_INSTANCE_GROUP_MANAGER_NAME = "gcp.gce.instance_group_manager.name"
_GCP_GCE_INSTANCE_GROUP_MANAGER_ZONE = "gcp.gce.instance_group_manager.zone"
_GCP_GCE_INSTANCE_GROUP_MANAGER_REGION = "gcp.gce.instance_group_manager.region"

_PRODUCT_NAME = "/sys/class/dmi/id/product_name"
_DEFAULT_METADATA_HOST = "169.254.169.254"

_PROJECT_ID = "project/project-id"
_INSTANCE_ID = "instance/id"
_INSTANCE_REGION = "instance/region"
_INSTANCE_ZONE = "instance/zone"
_INSTANCE_NAME = "instance/name"
_INSTANCE_HOSTNAME = "instance/hostname"
_INSTANCE_MACHINE_TYPE = "instance/machine-type"
_INSTANCE_IMAGE = "instance/image"
_INSTANCE_CREATED_BY = "instance/attributes/created-by"

_CLOUD_RUN_PATHS = (_PROJECT_ID, _INSTANCE_ID, _INSTANCE_REGION)
_COMPUTE_ENGINE_PATHS = (
    _PROJECT_ID,
    _INSTANCE_ID,
    _INSTANCE_ZONE,
    _INSTANCE_NAME,
    _INSTANCE_HOSTNAME,
    _INSTANCE_MACHINE_TYPE,
    _INSTANCE_IMAGE,
    _INSTANCE_CREATED_BY,
)

# https://cloud.google.com/compute/docs/instance-groups/getting-info-about-migs#checking_if_a_vm_instance_is_part_of_a_mig
_CREATED_BY_MIG = re.compile(
    r"projects/[^/]+/(zones|regions)/([^/]+)/instanceGroupManagers/([^/]+)"
)
_DECIMAL_INTEGER = re.compile(r"-?[0-9]+")
_INT64_MIN = -(2**63)
_INT64_MAX = 2**63 - 1


def gcp_platform(root, env):
    """Return the platform by the first check that matches, else ``None``.

    Reads files under ``root`` and variables in ``env`` only. The result is
    one of ``KUBERNETES``, ``OUT_OF_SCOPE``, ``CLOUD_RUN_JOB``,
    ``CLOUD_RUN_SERVICE`` and ``COMPUTE_ENGINE``.
    """
    if is_kubernetes(root, env):
        return KUBERNETES

    def is_set(name):
        return non_empty(env.get(name)) is not None

    if (
        (is_set("FUNCTION_TARGET") and not is_set("K_CONFIGURATION"))
        or is_set("GAE_SERVICE")
        or is_set("CLOUD_RUN_WORKER_POOL")
        or is_set("CLOUD_RUN_INSTANCE")
    ):
        return OUT_OF_SCOPE
    if is_set("CLOUD_RUN_JOB"):
        return CLOUD_RUN_JOB
    if is_set("K_SERVICE") and is_set("K_CONFIGURATION"):
        return CLOUD_RUN_SERVICE
    product_name = non_empty(read_file(root, _PRODUCT_NAME))
    if product_name is not None and product_name.startswith("Google"):
        return COMPUTE_ENGINE
    return None


def detect_gcp(root, env, metadata):
    """Return the GCP attributes for the platform the process runs on.

    ``root`` replaces ``/`` for every file read, ``env`` replaces the process
    environment, and ``metadata`` fetches from the metadata server (see
    :class:`~dash0.opentelemetry.gcp_metadata.HttpGcpMetadataClient`). Values
    are strings, except ``gcp.cloud_run.job.task_index``, an integer. Off GCP,
    on Kubernetes and on the platforms left to upstream the result is empty.
    """
    platform = gcp_platform(root, env)
    if platform == CLOUD_RUN_JOB:
        return _detect_cloud_run(
            env,
            metadata,
            "jobs",
            {
                _FAAS_NAME: non_empty(env.get("CLOUD_RUN_JOB")),
                _GCP_CLOUD_RUN_JOB_EXECUTION: non_empty(env.get("CLOUD_RUN_EXECUTION")),
                _GCP_CLOUD_RUN_JOB_TASK_INDEX: _task_index(
                    env.get("CLOUD_RUN_TASK_INDEX")
                ),
            },
        )
    if platform == CLOUD_RUN_SERVICE:
        return _detect_cloud_run(
            env,
            metadata,
            "services",
            {
                _FAAS_NAME: non_empty(env.get("K_SERVICE")),
                _FAAS_VERSION: non_empty(env.get("K_REVISION")),
            },
        )
    if platform == COMPUTE_ENGINE:
        return _detect_compute_engine(env, metadata)
    return {}


def _detect_cloud_run(env, metadata, collection, from_env):
    attributes = {_CLOUD_PROVIDER: "gcp", _CLOUD_PLATFORM: "gcp_cloud_run"}
    for key, value in from_env.items():
        _set_if_known(attributes, key, value)
    answers = _fetch(env, metadata, _CLOUD_RUN_PATHS)
    project = answers.get(_PROJECT_ID)
    region = _last_segment(answers.get(_INSTANCE_REGION))
    name = attributes.get(_FAAS_NAME)
    _set_if_known(attributes, _CLOUD_ACCOUNT_ID, project)
    _set_if_known(attributes, _CLOUD_REGION, region)
    _set_if_known(attributes, _FAAS_INSTANCE, answers.get(_INSTANCE_ID))
    if project and region and name:
        attributes[_CLOUD_RESOURCE_ID] = (
            f"//run.googleapis.com/projects/{project}/locations/{region}"
            f"/{collection}/{name}"
        )
    return attributes


def _detect_compute_engine(env, metadata):
    attributes = {_CLOUD_PROVIDER: "gcp", _CLOUD_PLATFORM: "gcp_compute_engine"}
    answers = _fetch(env, metadata, _COMPUTE_ENGINE_PATHS)
    project = answers.get(_PROJECT_ID)
    zone = _last_segment(answers.get(_INSTANCE_ZONE))
    name = answers.get(_INSTANCE_NAME)
    _set_if_known(attributes, _CLOUD_ACCOUNT_ID, project)
    _set_if_known(attributes, _CLOUD_AVAILABILITY_ZONE, zone)
    _set_if_known(attributes, _CLOUD_REGION, _region_of_zone(zone))
    if project and zone and name:
        attributes[_CLOUD_RESOURCE_ID] = (
            f"//compute.googleapis.com/projects/{project}/zones/{zone}/instances/{name}"
        )
    _set_if_known(attributes, _HOST_ID, answers.get(_INSTANCE_ID))
    _set_if_known(attributes, _HOST_NAME, name)
    _set_if_known(attributes, _GCP_GCE_INSTANCE_NAME, name)
    _set_if_known(
        attributes, _GCP_GCE_INSTANCE_HOSTNAME, answers.get(_INSTANCE_HOSTNAME)
    )
    _set_if_known(
        attributes, _HOST_TYPE, _last_segment(answers.get(_INSTANCE_MACHINE_TYPE))
    )
    _set_if_known(
        attributes, _HOST_IMAGE_NAME, _last_segment(answers.get(_INSTANCE_IMAGE))
    )
    mig = _CREATED_BY_MIG.fullmatch(answers.get(_INSTANCE_CREATED_BY) or "")
    if mig is not None:
        location_type, location, mig_name = mig.groups()
        attributes[_GCP_GCE_INSTANCE_GROUP_MANAGER_NAME] = mig_name
        if location_type == "zones":
            attributes[_GCP_GCE_INSTANCE_GROUP_MANAGER_ZONE] = location
        else:
            attributes[_GCP_GCE_INSTANCE_GROUP_MANAGER_REGION] = location
    return attributes


def _fetch(env, metadata, paths):
    """Return the answers to ``paths``, or none if the client fails."""
    host = non_empty(env.get("GCE_METADATA_HOST")) or _DEFAULT_METADATA_HOST
    try:
        return metadata.get(f"http://{host}", paths)
    except Exception:  # pylint: disable=broad-except
        return {}


def _region_of_zone(zone):
    """Return the region of a zone such as ``us-central1-a``, else ``None``."""
    if zone is None:
        return None
    dash = zone.rfind("-")
    return zone[:dash] if dash > 0 else None


def _task_index(value):
    index = non_empty(value)
    if index is None or not _DECIMAL_INTEGER.fullmatch(index):
        return None
    parsed = int(index)
    return parsed if _INT64_MIN <= parsed <= _INT64_MAX else None


def _last_segment(value):
    """Return what follows the last ``/`` in ``value``, or ``None`` if empty."""
    if value is None:
        return None
    return non_empty(value[value.rfind("/") + 1 :])


def _set_if_known(attributes, key, value):
    if value is not None and value != "":
        attributes[key] = value
