"""Local-state helpers shared by the cloud resource detectors.

Every function takes the filesystem root and the environment it reads, so the
detectors run against the shared fixtures without touching the machine.
"""

from os import path

_KUBERNETES_HOSTS_HEADER = "# Kubernetes-managed hosts file"
_ETC_HOSTS = "/etc/hosts"


def is_kubernetes(root, env):
    """Return whether the process runs in a Kubernetes pod.

    That is the case when ``KUBERNETES_SERVICE_HOST`` is set, or when
    ``/etc/hosts`` under ``root`` starts with the kubelet's header.
    """
    if non_empty(env.get("KUBERNETES_SERVICE_HOST")):
        return True
    hosts = read_file(root, _ETC_HOSTS)
    return hosts is not None and hosts.startswith(_KUBERNETES_HOSTS_HEADER)


def read_file(root, absolute_path):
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


def non_empty(value):
    """Return ``value`` trimmed, or ``None`` if nothing is left."""
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None
