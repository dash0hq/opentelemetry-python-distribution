"""AWS resource detection for the ``dash0_aws`` detector.

:func:`detect_aws` decides the platform from local state only, files and
environment variables, in this order, and stops at the first match:

1. Kubernetes: add nothing, the Dash0 operator sets the attributes.
2. Lambda: add nothing, the upstream Lambda detector covers it.
3. ECS: one round of calls to the task metadata endpoint.
4. EC2: the DMI files and cloud-init's ``instance-data.json``, then IMDSv2
   only for what the files lack.

No network call happens before the platform is known. Every input is
injected: a filesystem root, an environment and a metadata client, so tests run
against the shared fixtures without touching the machine.
"""

from json import loads
from os import path
from typing import NamedTuple

AWS_EC2 = "aws_ec2"
AWS_ECS = "aws_ecs"

_CLOUD_PROVIDER = "cloud.provider"
_CLOUD_PLATFORM = "cloud.platform"
_CLOUD_REGION = "cloud.region"
_CLOUD_AVAILABILITY_ZONE = "cloud.availability_zone"
_CLOUD_ACCOUNT_ID = "cloud.account.id"
_CLOUD_RESOURCE_ID = "cloud.resource_id"
_HOST_ID = "host.id"
_HOST_TYPE = "host.type"
_HOST_IMAGE_ID = "host.image.id"
_HOST_NAME = "host.name"
_CONTAINER_ID = "container.id"
_CONTAINER_NAME = "container.name"
_CONTAINER_IMAGE_ID = "container.image.id"
_CONTAINER_IMAGE_NAME = "container.image.name"
_CONTAINER_IMAGE_TAGS = "container.image.tags"
_AWS_ECS_CLUSTER_ARN = "aws.ecs.cluster.arn"
_AWS_ECS_CONTAINER_ARN = "aws.ecs.container.arn"
_AWS_ECS_LAUNCHTYPE = "aws.ecs.launchtype"
_AWS_ECS_SERVICE_NAME = "aws.ecs.service.name"
_AWS_ECS_TASK_ARN = "aws.ecs.task.arn"
_AWS_ECS_TASK_FAMILY = "aws.ecs.task.family"
_AWS_ECS_TASK_ID = "aws.ecs.task.id"
_AWS_ECS_TASK_REVISION = "aws.ecs.task.revision"
_AWS_LOG_GROUP_NAMES = "aws.log.group.names"
_AWS_LOG_GROUP_ARNS = "aws.log.group.arns"
_AWS_LOG_STREAM_NAMES = "aws.log.stream.names"
_AWS_LOG_STREAM_ARNS = "aws.log.stream.arns"

_KUBERNETES_HOSTS_HEADER = "# Kubernetes-managed hosts file"
_ETC_HOSTS = "/etc/hosts"
_DMI_DIRECTORY = "/sys/class/dmi/id"
_HYPERVISOR_UUID = "/sys/hypervisor/uuid"
_INSTANCE_DATA = "/run/cloud-init/instance-data.json"
_DEFAULT_IMDS_ENDPOINT = "http://169.254.169.254"
_NITRO_VENDOR = "Amazon EC2"
_XEN_VENDOR = "Xen"


class EcsMetadata(NamedTuple):
    """The parsed container and task documents of the ECS task metadata endpoint v4."""

    container: object
    task: object


class ImdsRequest(NamedTuple):
    """The IMDS documents to fetch."""

    identity_document: bool
    hostname: bool
    partition: bool


class ImdsMetadata(NamedTuple):
    """What IMDS returned. A field is ``None`` when its call failed or was not made."""

    identity_document: object = None
    hostname: str | None = None
    partition: str | None = None


class _Dmi(NamedTuple):
    sys_vendor: str | None
    bios_version: str | None
    board_asset_tag: str | None
    product_name: str | None


class _Ec2Identity(NamedTuple):
    account_id: str | None = None
    region: str | None = None
    availability_zone: str | None = None
    instance_id: str | None = None
    instance_type: str | None = None
    image_id: str | None = None
    partition: str | None = None
    hostname: str | None = None


class _Arn(NamedTuple):
    partition: str
    region: str
    account: str
    resource: str


def aws_platform(root, env):
    """Return ``aws_ecs`` or ``aws_ec2`` from local state, else ``None``.

    Reads files under ``root`` and variables in ``env`` only, and returns
    ``None`` on Kubernetes and Lambda.
    """
    if _is_kubernetes(root, env) or _non_empty(env.get("AWS_LAMBDA_FUNCTION_NAME")):
        return None
    if _non_empty(env.get("ECS_CONTAINER_METADATA_URI_V4")):
        return AWS_ECS
    if _is_ec2(root, _read_dmi(root)):
        return AWS_EC2
    return None


def detect_aws(root, env, metadata):
    """Return the AWS attributes for the platform the process runs on.

    ``root`` replaces ``/`` for every file read, ``env`` replaces the process
    environment, and ``metadata`` fetches from the ECS task metadata endpoint
    and IMDS (see :class:`~dash0.opentelemetry.aws_metadata.HttpAwsMetadataClient`).
    Array attributes are lists of strings, the rest strings. Off AWS, on
    Kubernetes and on Lambda the result is empty.
    """
    platform = aws_platform(root, env)
    if platform == AWS_ECS:
        uri = env["ECS_CONTAINER_METADATA_URI_V4"].strip().rstrip("/")
        return _detect_ecs(root, env, metadata, uri)
    if platform == AWS_EC2:
        return _detect_ec2(root, env, metadata)
    return {}


def _is_kubernetes(root, env):
    if _non_empty(env.get("KUBERNETES_SERVICE_HOST")):
        return True
    hosts = _read_file(root, _ETC_HOSTS)
    return hosts is not None and hosts.startswith(_KUBERNETES_HOSTS_HEADER)


def _read_dmi(root):
    def read(name):
        return _non_empty(_read_file(root, f"{_DMI_DIRECTORY}/{name}"))

    return _Dmi(
        sys_vendor=read("sys_vendor"),
        bios_version=read("bios_version"),
        board_asset_tag=read("board_asset_tag"),
        product_name=read("product_name"),
    )


def _is_ec2(root, dmi):
    if dmi.sys_vendor == _NITRO_VENDOR:
        return True
    if dmi.sys_vendor != _XEN_VENDOR:
        return False
    if dmi.bios_version is not None and dmi.bios_version.endswith(".amazon"):
        return True
    uuid = _non_empty(_read_file(root, _HYPERVISOR_UUID))
    return uuid is not None and uuid.lower().startswith("ec2")


def _host_from_dmi(dmi):
    """Return ``host.id`` and ``host.type`` from DMI, which only Nitro fills in."""
    attributes = {}
    if dmi.sys_vendor != _NITRO_VENDOR:
        return attributes
    if dmi.board_asset_tag is not None and dmi.board_asset_tag.startswith("i-"):
        attributes[_HOST_ID] = dmi.board_asset_tag
    if dmi.product_name is not None:
        attributes[_HOST_TYPE] = dmi.product_name
    return attributes


def _detect_ec2(root, env, metadata):
    dmi_host = _host_from_dmi(_read_dmi(root))
    from_dmi = _Ec2Identity(
        instance_id=dmi_host.get(_HOST_ID), instance_type=dmi_host.get(_HOST_TYPE)
    )
    from_files = _first_known(from_dmi, _identity_from_instance_data(root))
    attributes = {_CLOUD_PROVIDER: "aws", _CLOUD_PLATFORM: AWS_EC2}

    request = ImdsRequest(
        identity_document=_lacks_identity_document_field(from_files),
        hostname=from_files.hostname is None,
        partition=from_files.partition is None,
    )
    imds_disabled = (env.get("AWS_EC2_METADATA_DISABLED") or "").strip().lower()
    if any(request) and imds_disabled != "true":
        endpoint = (
            _non_empty(env.get("AWS_EC2_METADATA_SERVICE_ENDPOINT"))
            or _DEFAULT_IMDS_ENDPOINT
        ).rstrip("/")
        try:
            from_imds = _identity_from_imds(metadata.imds(endpoint, request))
        except Exception:  # pylint: disable=broad-except
            from_imds = _Ec2Identity()
        from_files = _first_known(from_files, from_imds)

    attributes.update(_ec2_attributes(from_files))
    return attributes


def _identity_from_instance_data(root):
    content = _read_file(root, _INSTANCE_DATA)
    if content is None:
        return _Ec2Identity()
    try:
        data = loads(content)
    except ValueError:
        return _Ec2Identity()
    v1 = _get(data, "v1")
    document = _get(data, "ds", "dynamic", "instance-identity", "document")
    meta_data = _get(data, "ds", "meta-data")
    return _Ec2Identity(
        account_id=_text(_get(document, "accountId")),
        region=_text(_get(v1, "region")),
        availability_zone=_text(_get(v1, "availability_zone")),
        instance_id=_text(_get(v1, "instance_id")),
        instance_type=_text(_get(document, "instanceType")),
        image_id=_text(_get(document, "imageId")),
        partition=_text(_get(meta_data, "services", "partition")),
        hostname=_text(_get(meta_data, "hostname")),
    )


def _identity_from_imds(imds):
    document = imds.identity_document
    return _Ec2Identity(
        account_id=_text(_get(document, "accountId")),
        region=_text(_get(document, "region")),
        availability_zone=_text(_get(document, "availabilityZone")),
        instance_id=_text(_get(document, "instanceId")),
        instance_type=_text(_get(document, "instanceType")),
        image_id=_text(_get(document, "imageId")),
        partition=_text(imds.partition),
        hostname=_text(imds.hostname),
    )


def _first_known(preferred, fallback):
    """Return ``preferred`` with each unknown field taken from ``fallback``."""
    return _Ec2Identity(
        *(
            first if first is not None else second
            for first, second in zip(preferred, fallback, strict=True)
        )
    )


def _lacks_identity_document_field(identity):
    return None in (
        identity.account_id,
        identity.region,
        identity.availability_zone,
        identity.instance_id,
        identity.instance_type,
        identity.image_id,
    )


def _ec2_attributes(identity):
    attributes = {}
    _set_if_known(attributes, _CLOUD_REGION, identity.region)
    _set_if_known(attributes, _CLOUD_AVAILABILITY_ZONE, identity.availability_zone)
    _set_if_known(attributes, _CLOUD_ACCOUNT_ID, identity.account_id)
    _set_if_known(attributes, _HOST_ID, identity.instance_id)
    _set_if_known(attributes, _HOST_TYPE, identity.instance_type)
    _set_if_known(attributes, _HOST_IMAGE_ID, identity.image_id)
    _set_if_known(attributes, _HOST_NAME, identity.hostname)
    if None not in (
        identity.partition,
        identity.region,
        identity.account_id,
        identity.instance_id,
    ):
        attributes[_CLOUD_RESOURCE_ID] = (
            f"arn:{identity.partition}:ec2:{identity.region}:"
            f"{identity.account_id}:instance/{identity.instance_id}"
        )
    return attributes


def _detect_ecs(root, env, metadata, uri):
    attributes = {_CLOUD_PROVIDER: "aws", _CLOUD_PLATFORM: AWS_ECS}
    try:
        ecs = metadata.ecs_metadata(uri)
        if ecs is not None:
            attributes.update(_ecs_attributes(ecs, _read_dmi(root), env))
    except Exception:  # pylint: disable=broad-except
        pass
    return attributes


def _parse_arn(value):
    arn = _text(value)
    if arn is None:
        return None
    parts = arn.split(":")
    if len(parts) < 6 or parts[0] != "arn":
        return None
    return _Arn(
        partition=parts[1],
        region=parts[3],
        account=parts[4],
        resource=":".join(parts[5:]),
    )


def _ecs_attributes(ecs, dmi, env):
    container = ecs.container
    task = ecs.task
    attributes = {}

    task_arn_value = _text(_get(task, "TaskARN"))
    task_arn = _parse_arn(task_arn_value)
    _set_if_known(attributes, _AWS_ECS_TASK_ARN, task_arn_value)
    if task_arn is not None:
        _set_if_known(attributes, _CLOUD_REGION, _non_empty(task_arn.region))
        _set_if_known(attributes, _CLOUD_ACCOUNT_ID, _non_empty(task_arn.account))
        _set_if_known(attributes, _AWS_ECS_TASK_ID, _last_segment(task_arn.resource))
    _set_if_known(
        attributes, _CLOUD_AVAILABILITY_ZONE, _text(_get(task, "AvailabilityZone"))
    )

    container_arn = _text(_get(container, "ContainerARN"))
    _set_if_known(attributes, _CLOUD_RESOURCE_ID, container_arn)
    _set_if_known(attributes, _AWS_ECS_CONTAINER_ARN, container_arn)

    cluster = _text(_get(task, "Cluster"))
    if cluster is not None and cluster.startswith("arn:"):
        attributes[_AWS_ECS_CLUSTER_ARN] = cluster
    elif cluster is not None and task_arn is not None:
        attributes[_AWS_ECS_CLUSTER_ARN] = (
            f"arn:{task_arn.partition}:ecs:{task_arn.region}:"
            f"{task_arn.account}:cluster/{cluster}"
        )

    launch_type = _text(_get(task, "LaunchType"))
    if launch_type is not None:
        attributes[_AWS_ECS_LAUNCHTYPE] = launch_type.lower()
    _set_if_known(attributes, _AWS_ECS_TASK_FAMILY, _text(_get(task, "Family")))
    _set_if_known(attributes, _AWS_ECS_TASK_REVISION, _text(_get(task, "Revision")))
    _set_if_known(attributes, _AWS_ECS_SERVICE_NAME, _text(_get(task, "ServiceName")))

    _set_if_known(attributes, _CONTAINER_ID, _text(_get(container, "DockerId")))
    _set_if_known(attributes, _CONTAINER_NAME, _text(_get(container, "DockerName")))
    _set_if_known(attributes, _CONTAINER_IMAGE_ID, _text(_get(container, "ImageID")))
    image_name, image_tag = _split_image_reference(_text(_get(container, "Image")))
    _set_if_known(attributes, _CONTAINER_IMAGE_NAME, image_name)
    if image_tag is not None:
        attributes[_CONTAINER_IMAGE_TAGS] = [image_tag]

    if _get(container, "LogDriver") == "awslogs":
        attributes.update(_ecs_log_attributes(_get(container, "LogOptions"), task_arn))

    # On Fargate the DMI files describe a host outside the customer's account.
    if launch_type is not None:
        on_ec2 = launch_type.upper() == "EC2"
    else:
        on_ec2 = (env.get("AWS_EXECUTION_ENV") or "").strip() == "AWS_ECS_EC2"
    if on_ec2:
        attributes.update(_host_from_dmi(dmi))
    return attributes


def _split_image_reference(reference):
    """Return the name and tag of an image reference, ignoring any digest."""
    if reference is None:
        return None, None
    without_digest = reference.split("@", 1)[0]
    colon = without_digest.rfind(":")
    if colon > without_digest.rfind("/"):
        return (
            _non_empty(without_digest[:colon]),
            _non_empty(without_digest[colon + 1 :]),
        )
    return _non_empty(without_digest), None


def _ecs_log_attributes(options, task_arn):
    group = _text(_get(options, "awslogs-group"))
    if group is None:
        return {}
    stream = _text(_get(options, "awslogs-stream"))
    attributes = {_AWS_LOG_GROUP_NAMES: [group]}
    if stream is not None:
        attributes[_AWS_LOG_STREAM_NAMES] = [stream]
    if task_arn is None:
        return attributes
    region = _text(_get(options, "awslogs-region")) or _non_empty(task_arn.region)
    if region is None:
        return attributes
    group_arn = (
        f"arn:{task_arn.partition}:logs:{region}:{task_arn.account}:log-group:{group}"
    )
    attributes[_AWS_LOG_GROUP_ARNS] = [group_arn]
    if stream is not None:
        attributes[_AWS_LOG_STREAM_ARNS] = [f"{group_arn}:log-stream:{stream}"]
    return attributes


def _read_file(root, absolute_path):
    """Return the text of ``absolute_path`` under ``root``, or ``None``."""
    try:
        with open(
            path.join(root, absolute_path.lstrip("/")),
            encoding="utf8",
            errors="replace",
        ) as file:
            return file.read()
    except (OSError, ValueError):
        return None


def _get(value, *keys):
    """Return the value at ``keys`` in nested dictionaries, or ``None``."""
    for key in keys:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


def _set_if_known(attributes, key, value):
    if value is not None:
        attributes[key] = value


def _last_segment(resource):
    segments = resource.split("/")
    return _non_empty(segments[-1]) if len(segments) > 1 else None


def _text(value):
    """Return a JSON string or number as trimmed text, else ``None``."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return str(value)
    return _non_empty(value) if isinstance(value, str) else None


def _non_empty(value):
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None
