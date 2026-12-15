"""The rules of :func:`detect_aws`, against a fake root and a fake metadata client."""

from json import dumps

import pytest
from dash0.opentelemetry.aws_detection import (
    AWS_EC2,
    AWS_ECS,
    EcsMetadata,
    ImdsMetadata,
    ImdsRequest,
    aws_platform,
    detect_aws,
)

_ACCOUNT = "123456789012"
_INSTANCE_ID = "i-0123456789abcdef0"
_REGION = "us-west-2"
_HOSTNAME = "ip-192-0-2-10.us-west-2.compute.internal"

_NITRO_DMI = {
    "sys/class/dmi/id/sys_vendor": "Amazon EC2\n",
    "sys/class/dmi/id/bios_version": "1.0\n",
    "sys/class/dmi/id/board_asset_tag": f"{_INSTANCE_ID}\n",
    "sys/class/dmi/id/product_name": "t3.micro\n",
}

_XEN_DMI = {
    "sys/class/dmi/id/sys_vendor": "Xen\n",
    "sys/class/dmi/id/bios_version": "4.11.amazon\n",
    "sys/class/dmi/id/product_name": "HVM domU\n",
}

_IDENTITY_DOCUMENT = {
    "accountId": _ACCOUNT,
    "availabilityZone": "us-west-2c",
    "imageId": "ami-0123456789abcdef0",
    "instanceId": _INSTANCE_ID,
    "instanceType": "t3.micro",
    "region": _REGION,
}


def _instance_data(document=None, hostname=_HOSTNAME, partition="aws"):
    meta_data = {}
    if hostname is not None:
        meta_data["hostname"] = hostname
    if partition is not None:
        meta_data["services"] = {"partition": partition}
    return dumps(
        {
            "v1": {
                "region": _REGION,
                "availability_zone": "us-west-2c",
                "instance_id": _INSTANCE_ID,
            },
            "ds": {
                "dynamic": {
                    "instance-identity": {
                        "document": _IDENTITY_DOCUMENT if document is None else document
                    }
                },
                "meta-data": meta_data,
            },
        }
    )


_EXPECTED_EC2 = {
    "cloud.provider": "aws",
    "cloud.platform": "aws_ec2",
    "cloud.region": _REGION,
    "cloud.availability_zone": "us-west-2c",
    "cloud.account.id": _ACCOUNT,
    "cloud.resource_id": f"arn:aws:ec2:{_REGION}:{_ACCOUNT}:instance/{_INSTANCE_ID}",
    "host.id": _INSTANCE_ID,
    "host.type": "t3.micro",
    "host.image.id": "ami-0123456789abcdef0",
    "host.name": _HOSTNAME,
}

_IMDS_ANSWERS = ImdsMetadata(
    identity_document=_IDENTITY_DOCUMENT, hostname=_HOSTNAME, partition="aws"
)

_TASK_ARN = (
    f"arn:aws:ecs:{_REGION}:{_ACCOUNT}:task/my-cluster/0123456789abcdef0123456789abcdef"
)
_CONTAINER_ARN = (
    f"arn:aws:ecs:{_REGION}:{_ACCOUNT}:container/my-cluster/"
    "0123456789abcdef0123456789abcdef/1a2b3c4d"
)
_CLUSTER_ARN = f"arn:aws:ecs:{_REGION}:{_ACCOUNT}:cluster/my-cluster"
_ECS_ENV = {"ECS_CONTAINER_METADATA_URI_V4": "http://169.254.170.2/v4/abc"}


def _ecs_metadata(task=None, container=None):
    return EcsMetadata(
        container={"ContainerARN": _CONTAINER_ARN, **(container or {})},
        task={
            "Cluster": _CLUSTER_ARN,
            "TaskARN": _TASK_ARN,
            "Family": "my-family",
            "Revision": "3",
            "AvailabilityZone": "us-west-2a",
            "LaunchType": "FARGATE",
            **(task or {}),
        },
    )


class _FakeMetadataClient:
    """Answer from fixed values and record every call."""

    def __init__(self, ecs=None, imds=None, fail=False):
        self.ecs = ecs
        self.imds_answer = imds if imds is not None else ImdsMetadata()
        self.fail = fail
        self.ecs_calls = []
        self.imds_calls = []

    def ecs_metadata(self, uri):
        self.ecs_calls.append(uri)
        if self.fail:
            raise OSError("unreachable")
        return self.ecs

    def imds(self, endpoint, request):
        self.imds_calls.append((endpoint, request))
        if self.fail:
            raise OSError("unreachable")
        return self.imds_answer


@pytest.fixture
def root(tmp_path):
    """Return a function that writes files under a fake root and returns its path."""

    def make(files):
        for relative, content in files.items():
            file = tmp_path / relative
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(content, encoding="utf8")
        return str(tmp_path)

    return make


class TestOffAws:
    def test_adds_nothing_and_makes_no_call(self, root):
        client = _FakeMetadataClient()
        assert (
            detect_aws(root({"etc/hosts": "127.0.0.1 localhost\n"}), {}, client) == {}
        )
        assert client.ecs_calls == client.imds_calls == []

    def test_adds_nothing_for_a_xen_host_that_is_not_on_aws(self, root):
        files = {
            "sys/class/dmi/id/sys_vendor": "Xen\n",
            "sys/class/dmi/id/bios_version": "4.2\n",
            "sys/hypervisor/uuid": "f00dbeef-0000-0000-0000-000000000000\n",
        }
        client = _FakeMetadataClient()
        assert detect_aws(root(files), {}, client) == {}
        assert client.imds_calls == []

    def test_adds_nothing_without_sysfs(self, tmp_path):
        assert detect_aws(str(tmp_path), {}, _FakeMetadataClient()) == {}


class TestLambda:
    def test_adds_nothing_and_makes_no_call_even_on_ec2_hardware(self, root):
        client = _FakeMetadataClient()
        env = {"AWS_LAMBDA_FUNCTION_NAME": "my-function"}
        assert detect_aws(root(_NITRO_DMI), env, client) == {}
        assert client.imds_calls == []

    def test_ignores_an_empty_function_name(self, root):
        env = {"AWS_LAMBDA_FUNCTION_NAME": " "}
        assert aws_platform(root(_NITRO_DMI), env) == AWS_EC2


class TestKubernetes:
    def test_adds_nothing_when_the_kubelet_manages_etc_hosts(self, root):
        files = {**_NITRO_DMI, "etc/hosts": "# Kubernetes-managed hosts file.\n"}
        client = _FakeMetadataClient()
        assert detect_aws(root(files), {}, client) == {}
        assert client.imds_calls == []

    def test_adds_nothing_for_a_host_network_pod(self, root):
        files = {
            **_NITRO_DMI,
            "etc/hosts": "# Kubernetes-managed hosts file (host network).\n",
        }
        assert detect_aws(root(files), {}, _FakeMetadataClient()) == {}

    def test_adds_nothing_when_kubernetes_service_host_is_set(self, root):
        env = {"KUBERNETES_SERVICE_HOST": "10.0.0.1"}
        assert detect_aws(root(_NITRO_DMI), env, _FakeMetadataClient()) == {}

    def test_goes_before_ecs(self, root):
        env = {**_ECS_ENV, "KUBERNETES_SERVICE_HOST": "10.0.0.1"}
        client = _FakeMetadataClient(ecs=_ecs_metadata())
        assert detect_aws(root({}), env, client) == {}
        assert client.ecs_calls == []

    def test_requires_the_header_on_the_first_line(self, root):
        files = {
            **_NITRO_DMI,
            "etc/hosts": "127.0.0.1 localhost\n# Kubernetes-managed hosts file.\n",
        }
        assert aws_platform(root(files), {}) == AWS_EC2


class TestEc2:
    def test_reads_everything_from_the_files_on_nitro_without_calling_imds(self, root):
        files = {**_NITRO_DMI, "run/cloud-init/instance-data.json": _instance_data()}
        client = _FakeMetadataClient()
        assert detect_aws(root(files), {}, client) == _EXPECTED_EC2
        assert client.imds_calls == []

    def test_reads_everything_from_the_files_on_xen(self, root):
        files = {**_XEN_DMI, "run/cloud-init/instance-data.json": _instance_data()}
        client = _FakeMetadataClient()
        assert detect_aws(root(files), {}, client) == _EXPECTED_EC2
        assert client.imds_calls == []

    @pytest.mark.parametrize(
        "uuid",
        [
            "ec2e1916-9099-7caf-fd21-0123456789ab",
            "EC2E1916-9099-7CAF-FD21-0123456789AB",
        ],
    )
    def test_recognizes_xen_by_the_hypervisor_uuid(self, root, uuid):
        files = {
            "sys/class/dmi/id/sys_vendor": "Xen\n",
            "sys/class/dmi/id/bios_version": "4.2\n",
            "sys/hypervisor/uuid": f"{uuid}\n",
        }
        assert aws_platform(root(files), {}) == AWS_EC2

    def test_does_not_match_the_hypervisor_uuid_without_the_xen_vendor(self, root):
        files = {
            "sys/class/dmi/id/sys_vendor": "QEMU\n",
            "sys/hypervisor/uuid": "ec2e1916-9099-7caf-fd21-0123456789ab\n",
        }
        assert aws_platform(root(files), {}) is None

    def test_uses_dmi_in_a_container_and_fills_the_rest_from_imds(self, root):
        client = _FakeMetadataClient(imds=_IMDS_ANSWERS)
        assert detect_aws(root(_NITRO_DMI), {}, client) == _EXPECTED_EC2
        assert client.imds_calls == [
            ("http://169.254.169.254", ImdsRequest(True, True, True))
        ]

    def test_asks_imds_only_for_the_hostname_when_instance_data_lacks_it(self, root):
        files = {
            **_NITRO_DMI,
            "run/cloud-init/instance-data.json": _instance_data(hostname=None),
        }
        client = _FakeMetadataClient(imds=_IMDS_ANSWERS)
        assert detect_aws(root(files), {}, client) == _EXPECTED_EC2
        assert client.imds_calls[0][1] == ImdsRequest(False, True, False)

    def test_asks_imds_for_the_identity_document_when_instance_data_lacks_a_field(
        self, root
    ):
        document = {k: v for k, v in _IDENTITY_DOCUMENT.items() if k != "imageId"}
        files = {
            **_NITRO_DMI,
            "run/cloud-init/instance-data.json": _instance_data(document=document),
        }
        client = _FakeMetadataClient(imds=_IMDS_ANSWERS)
        assert detect_aws(root(files), {}, client) == _EXPECTED_EC2
        assert client.imds_calls[0][1] == ImdsRequest(True, False, False)

    def test_asks_imds_only_for_the_partition_when_instance_data_lacks_it(self, root):
        files = {
            **_NITRO_DMI,
            "run/cloud-init/instance-data.json": _instance_data(partition=None),
        }
        client = _FakeMetadataClient(imds=_IMDS_ANSWERS)
        assert detect_aws(root(files), {}, client) == _EXPECTED_EC2
        assert client.imds_calls[0][1] == ImdsRequest(False, False, True)

    @pytest.mark.parametrize("value", ["true", "TRUE", " True "])
    def test_does_not_call_imds_when_aws_ec2_metadata_disabled_is_true(
        self, root, value
    ):
        client = _FakeMetadataClient(imds=_IMDS_ANSWERS)
        env = {"AWS_EC2_METADATA_DISABLED": value}
        assert detect_aws(root(_NITRO_DMI), env, client) == {
            "cloud.provider": "aws",
            "cloud.platform": "aws_ec2",
            "host.id": _INSTANCE_ID,
            "host.type": "t3.micro",
        }
        assert client.imds_calls == []

    def test_calls_imds_when_aws_ec2_metadata_disabled_has_another_value(self, root):
        client = _FakeMetadataClient(imds=_IMDS_ANSWERS)
        env = {"AWS_EC2_METADATA_DISABLED": "false"}
        assert detect_aws(root(_NITRO_DMI), env, client) == _EXPECTED_EC2

    def test_uses_aws_ec2_metadata_service_endpoint(self, root):
        client = _FakeMetadataClient(imds=_IMDS_ANSWERS)
        env = {"AWS_EC2_METADATA_SERVICE_ENDPOINT": "http://[fd00:ec2::254]/"}
        detect_aws(root(_NITRO_DMI), env, client)
        assert client.imds_calls[0][0] == "http://[fd00:ec2::254]"

    def test_keeps_the_file_attributes_when_imds_fails(self, root):
        client = _FakeMetadataClient(fail=True)
        assert detect_aws(root(_NITRO_DMI), {}, client) == {
            "cloud.provider": "aws",
            "cloud.platform": "aws_ec2",
            "host.id": _INSTANCE_ID,
            "host.type": "t3.micro",
        }

    def test_keeps_what_imds_returned_when_the_identity_document_call_failed(
        self, root
    ):
        client = _FakeMetadataClient(
            imds=ImdsMetadata(hostname=_HOSTNAME, partition="aws")
        )
        assert detect_aws(root(_NITRO_DMI), {}, client) == {
            "cloud.provider": "aws",
            "cloud.platform": "aws_ec2",
            "host.id": _INSTANCE_ID,
            "host.type": "t3.micro",
            "host.name": _HOSTNAME,
        }

    def test_omits_cloud_resource_id_without_a_partition(self, root):
        client = _FakeMetadataClient(imds=_IMDS_ANSWERS._replace(partition=None))
        attributes = detect_aws(root(_NITRO_DMI), {}, client)
        assert "cloud.resource_id" not in attributes
        assert attributes["cloud.account.id"] == _ACCOUNT

    def test_builds_cloud_resource_id_from_the_partition(self, root):
        client = _FakeMetadataClient(imds=_IMDS_ANSWERS._replace(partition="aws-cn"))
        attributes = detect_aws(root(_NITRO_DMI), {}, client)
        assert attributes["cloud.resource_id"] == (
            f"arn:aws-cn:ec2:{_REGION}:{_ACCOUNT}:instance/{_INSTANCE_ID}"
        )

    def test_prefers_the_files_over_imds(self, root):
        files = {
            **_NITRO_DMI,
            "run/cloud-init/instance-data.json": _instance_data(hostname=None),
        }
        client = _FakeMetadataClient(
            imds=ImdsMetadata(
                identity_document={**_IDENTITY_DOCUMENT, "region": "eu-west-1"},
                hostname=_HOSTNAME,
            )
        )
        assert detect_aws(root(files), {}, client)["cloud.region"] == _REGION

    def test_prefers_dmi_over_instance_data_for_host_id_and_host_type(self, root):
        files = {
            **_NITRO_DMI,
            "sys/class/dmi/id/board_asset_tag": "i-0fffffffffffffff0\n",
            "sys/class/dmi/id/product_name": "m7g.large\n",
            "run/cloud-init/instance-data.json": _instance_data(),
        }
        attributes = detect_aws(root(files), {}, _FakeMetadataClient())
        assert attributes["host.id"] == "i-0fffffffffffffff0"
        assert attributes["host.type"] == "m7g.large"

    def test_ignores_a_board_asset_tag_that_is_not_an_instance_id(self, root):
        files = {**_NITRO_DMI, "sys/class/dmi/id/board_asset_tag": "Not Specified\n"}
        client = _FakeMetadataClient(fail=True)
        assert "host.id" not in detect_aws(root(files), {}, client)

    def test_treats_malformed_instance_data_as_absent(self, root):
        files = {**_NITRO_DMI, "run/cloud-init/instance-data.json": "{not json"}
        client = _FakeMetadataClient(imds=_IMDS_ANSWERS)
        assert detect_aws(root(files), {}, client) == _EXPECTED_EC2

    def test_adds_only_the_gate_attributes_on_xen_when_imds_fails(self, root):
        client = _FakeMetadataClient(fail=True)
        assert detect_aws(root(_XEN_DMI), {}, client) == {
            "cloud.provider": "aws",
            "cloud.platform": "aws_ec2",
        }


class TestEcs:
    def test_makes_one_metadata_call_and_no_imds_call(self, root):
        client = _FakeMetadataClient(ecs=_ecs_metadata())
        env = {"ECS_CONTAINER_METADATA_URI_V4": "http://169.254.170.2/v4/abc/"}
        detect_aws(root(_NITRO_DMI), env, client)
        assert client.ecs_calls == ["http://169.254.170.2/v4/abc"]
        assert client.imds_calls == []

    def test_reports_a_fargate_task_without_host_attributes(self, root):
        client = _FakeMetadataClient(ecs=_ecs_metadata())
        assert detect_aws(root(_NITRO_DMI), _ECS_ENV, client) == {
            "cloud.provider": "aws",
            "cloud.platform": "aws_ecs",
            "cloud.region": _REGION,
            "cloud.account.id": _ACCOUNT,
            "cloud.availability_zone": "us-west-2a",
            "cloud.resource_id": _CONTAINER_ARN,
            "aws.ecs.container.arn": _CONTAINER_ARN,
            "aws.ecs.task.arn": _TASK_ARN,
            "aws.ecs.task.id": "0123456789abcdef0123456789abcdef",
            "aws.ecs.task.family": "my-family",
            "aws.ecs.task.revision": "3",
            "aws.ecs.cluster.arn": _CLUSTER_ARN,
            "aws.ecs.launchtype": "fargate",
        }

    def test_reports_the_host_on_ecs_on_ec2_and_builds_the_cluster_arn(self, root):
        client = _FakeMetadataClient(
            ecs=_ecs_metadata(task={"LaunchType": "EC2", "Cluster": "short"})
        )
        attributes = detect_aws(root(_NITRO_DMI), _ECS_ENV, client)
        assert attributes["aws.ecs.launchtype"] == "ec2"
        assert attributes["aws.ecs.cluster.arn"] == (
            f"arn:aws:ecs:{_REGION}:{_ACCOUNT}:cluster/short"
        )
        assert attributes["host.id"] == _INSTANCE_ID
        assert attributes["host.type"] == "t3.micro"
        assert attributes["cloud.platform"] == "aws_ecs"

    def test_reports_the_host_from_aws_execution_env_without_a_launch_type(self, root):
        client = _FakeMetadataClient(ecs=_ecs_metadata(task={"LaunchType": None}))
        env = {**_ECS_ENV, "AWS_EXECUTION_ENV": "AWS_ECS_EC2"}
        attributes = detect_aws(root(_NITRO_DMI), env, client)
        assert attributes["host.id"] == _INSTANCE_ID
        assert "aws.ecs.launchtype" not in attributes

    def test_does_not_report_the_host_on_fargate_from_aws_execution_env(self, root):
        client = _FakeMetadataClient(ecs=_ecs_metadata(task={"LaunchType": None}))
        env = {**_ECS_ENV, "AWS_EXECUTION_ENV": "AWS_ECS_FARGATE"}
        assert "host.id" not in detect_aws(root(_NITRO_DMI), env, client)

    @pytest.mark.parametrize(
        ("task", "expected"),
        [
            ({"ServiceName": "my-service"}, "my-service"),
            ({"ServiceName": ""}, None),
            ({}, None),
        ],
    )
    def test_sets_the_service_name_from_service_name_only(self, root, task, expected):
        task = {**task, "Group": "family:my-family"}
        client = _FakeMetadataClient(ecs=_ecs_metadata(task=task))
        attributes = detect_aws(root({}), _ECS_ENV, client)
        assert attributes.get("aws.ecs.service.name") == expected

    def test_reports_the_container_and_its_image(self, root):
        container = {
            "DockerId": "abc123",
            "DockerName": "ecs-my-family-3-app",
            "Image": "public.ecr.aws/amazonlinux/amazonlinux:2023",
            "ImageID": "sha256:0123",
        }
        client = _FakeMetadataClient(ecs=_ecs_metadata(container=container))
        attributes = detect_aws(root({}), _ECS_ENV, client)
        assert attributes["container.id"] == "abc123"
        assert attributes["container.name"] == "ecs-my-family-3-app"
        assert attributes["container.image.id"] == "sha256:0123"
        assert (
            attributes["container.image.name"]
            == "public.ecr.aws/amazonlinux/amazonlinux"
        )
        assert attributes["container.image.tags"] == ["2023"]

    @pytest.mark.parametrize(
        ("image", "name", "tags"),
        [
            ("nginx", "nginx", None),
            ("nginx:1.27", "nginx", ["1.27"]),
            ("registry.example.com:5000/app", "registry.example.com:5000/app", None),
            (
                "registry.example.com:5000/app:v2",
                "registry.example.com:5000/app",
                ["v2"],
            ),
            ("app@sha256:abcd", "app", None),
            ("app:v3@sha256:abcd", "app", ["v3"]),
        ],
    )
    def test_splits_the_image_reference(self, root, image, name, tags):
        client = _FakeMetadataClient(ecs=_ecs_metadata(container={"Image": image}))
        attributes = detect_aws(root({}), _ECS_ENV, client)
        assert attributes["container.image.name"] == name
        assert attributes.get("container.image.tags") == tags

    def test_reports_the_awslogs_group_and_stream(self, root):
        container = {
            "LogDriver": "awslogs",
            "LogOptions": {"awslogs-group": "/my-group", "awslogs-stream": "app/1"},
        }
        client = _FakeMetadataClient(ecs=_ecs_metadata(container=container))
        attributes = detect_aws(root({}), _ECS_ENV, client)
        group_arn = f"arn:aws:logs:{_REGION}:{_ACCOUNT}:log-group:/my-group"
        assert attributes["aws.log.group.names"] == ["/my-group"]
        assert attributes["aws.log.group.arns"] == [group_arn]
        assert attributes["aws.log.stream.names"] == ["app/1"]
        assert attributes["aws.log.stream.arns"] == [f"{group_arn}:log-stream:app/1"]

    def test_uses_awslogs_region_for_the_log_arns(self, root):
        container = {
            "LogDriver": "awslogs",
            "LogOptions": {"awslogs-group": "g", "awslogs-region": "eu-central-1"},
        }
        client = _FakeMetadataClient(ecs=_ecs_metadata(container=container))
        attributes = detect_aws(root({}), _ECS_ENV, client)
        assert attributes["aws.log.group.arns"] == [
            f"arn:aws:logs:eu-central-1:{_ACCOUNT}:log-group:g"
        ]
        assert "aws.log.stream.names" not in attributes

    def test_reports_no_logs_for_another_log_driver(self, root):
        container = {"LogDriver": "json-file", "LogOptions": {"awslogs-group": "g"}}
        client = _FakeMetadataClient(ecs=_ecs_metadata(container=container))
        attributes = detect_aws(root({}), _ECS_ENV, client)
        assert not [key for key in attributes if key.startswith("aws.log.")]

    @pytest.mark.parametrize(
        "client", [_FakeMetadataClient(ecs=None), _FakeMetadataClient(fail=True)]
    )
    def test_keeps_the_provider_and_platform_when_the_metadata_call_fails(
        self, root, client
    ):
        assert detect_aws(root(_NITRO_DMI), _ECS_ENV, client) == {
            "cloud.provider": "aws",
            "cloud.platform": "aws_ecs",
        }

    def test_never_reports_ec2_when_the_ecs_check_matches(self, root):
        files = {**_NITRO_DMI, "run/cloud-init/instance-data.json": _instance_data()}
        assert aws_platform(root(files), _ECS_ENV) == AWS_ECS
        client = _FakeMetadataClient(ecs=_ecs_metadata())
        assert detect_aws(root(files), _ECS_ENV, client)["cloud.platform"] == "aws_ecs"
