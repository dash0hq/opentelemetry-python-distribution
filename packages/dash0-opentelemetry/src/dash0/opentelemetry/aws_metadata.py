"""HTTP client for the ECS task metadata endpoint and IMDSv2.

Detection runs synchronously at startup, so each lookup has one short deadline
that covers all of its calls, and nothing is retried. Requests bypass any
configured proxy, because both endpoints are link-local.
"""

from json import loads
from time import monotonic
from urllib.request import ProxyHandler, Request, build_opener

from .aws_detection import EcsMetadata, ImdsMetadata

ECS_TIMEOUT_SECONDS = 1.0
"""Deadline for the two ECS calls together. The endpoint measured 8 to 115 ms."""

IMDS_TIMEOUT_SECONDS = 1.0
"""Deadline for all IMDS calls together.

IMDS measured 8 to 12 ms where it answers. From a bridge-mode container at hop
limit 1 the token call hangs, so this deadline is what such a container pays
on every start.
"""

_IMDS_TOKEN_TTL_SECONDS = "60"


class HttpAwsMetadataClient:
    """Fetch ECS task metadata and IMDS documents over HTTP."""

    def __init__(
        self, ecs_timeout=ECS_TIMEOUT_SECONDS, imds_timeout=IMDS_TIMEOUT_SECONDS
    ):
        self._ecs_timeout = ecs_timeout
        self._imds_timeout = imds_timeout
        self._opener = build_opener(ProxyHandler({}))

    def ecs_metadata(self, uri):
        """Return the container document (``uri``) and the task document (``uri/task``).

        Returns ``None`` if either call fails or the deadline passes.
        """
        deadline = monotonic() + self._ecs_timeout
        try:
            container = loads(self._request("GET", uri, {}, deadline))
            task = loads(self._request("GET", f"{uri}/task", {}, deadline))
        except Exception:  # pylint: disable=broad-except
            return None
        return EcsMetadata(container=container, task=task)

    def imds(self, endpoint, request):
        """Return what ``request`` asks for from IMDSv2, after one token call.

        A call that fails or runs past the deadline leaves its field ``None``.
        """
        deadline = monotonic() + self._imds_timeout
        try:
            token = self._request(
                "PUT",
                f"{endpoint}/latest/api/token",
                {"X-aws-ec2-metadata-token-ttl-seconds": _IMDS_TOKEN_TTL_SECONDS},
                deadline,
            )
        except Exception:  # pylint: disable=broad-except
            return ImdsMetadata()
        headers = {"X-aws-ec2-metadata-token": token}

        def fetch(wanted, document_path, parse):
            if not wanted:
                return None
            try:
                return parse(
                    self._request(
                        "GET", f"{endpoint}{document_path}", headers, deadline
                    )
                )
            except Exception:  # pylint: disable=broad-except
                return None

        return ImdsMetadata(
            identity_document=fetch(
                request.identity_document,
                "/latest/dynamic/instance-identity/document",
                loads,
            ),
            hostname=fetch(request.hostname, "/latest/meta-data/hostname", str.strip),
            partition=fetch(
                request.partition, "/latest/meta-data/services/partition", str.strip
            ),
        )

    def _request(self, method, url, headers, deadline):
        """Return the body of one request. Raise on a non-2xx status or a timeout."""
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError(f"no time left for {method} {url}")
        with self._opener.open(
            Request(url, headers=headers, method=method), timeout=remaining
        ) as response:
            return response.read().decode("utf8")
