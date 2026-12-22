"""Place the Dash0 cloud detectors among the resource detectors on both paths.

Each cloud detector in :data:`CLOUD_DETECTORS` runs by default, after every
other detector, without being named in ``OTEL_EXPERIMENTAL_RESOURCE_DETECTORS``
or a configuration file. It is only added where local state shows its
platform, so elsewhere the SDK resolves no extra detector. While it is on, it
takes the place of the upstream detectors it replaces:

- ``dash0_aws`` replaces ``aws_ec2``, ``aws_ecs`` and ``aws_eks``.
  ``aws_lambda`` and ``aws_elastic_beanstalk`` stay.
- ``dash0_gcp`` replaces ``gcp`` and ``gcp_resource_detector``, except on
  Cloud Functions (1st gen), App Engine and Cloud Run worker pools and
  instances, where nothing else sets the attributes.

Its opt-out variable set to ``false`` turns it off: it is not added, the
upstream detectors stay as configured, and an entry naming it is dropped.
"""

from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import fields
from logging import getLogger
from os import environ
from typing import NamedTuple

from opentelemetry.sdk.environment_variables import (
    OTEL_EXPERIMENTAL_RESOURCE_DETECTORS,
)

from ._environment_variables import (
    DASH0_AWS_RESOURCE_DETECTION,
    DASH0_GCP_RESOURCE_DETECTION,
)
from .aws_detection import aws_platform
from .gcp_detection import DETECTED_PLATFORMS, OUT_OF_SCOPE, gcp_platform
from .settings import detection_enabled

_logger = getLogger(__name__)


class CloudDetector(NamedTuple):
    """A Dash0 cloud detector and the upstream detectors it replaces."""

    name: str
    opt_out_variable: str
    replaced_upstream: tuple[str, ...]
    platform_is_known: Callable[[str, dict], bool]
    """Whether files under the root and the environment show the platform."""
    keeps_upstream: Callable[[str, dict], bool]
    """Whether the replaced upstream detectors stay, although it is on."""


DASH0_AWS = "dash0_aws"
DASH0_GCP = "dash0_gcp"

CLOUD_DETECTORS = (
    CloudDetector(
        name=DASH0_AWS,
        opt_out_variable=DASH0_AWS_RESOURCE_DETECTION,
        replaced_upstream=("aws_ec2", "aws_ecs", "aws_eks"),
        platform_is_known=lambda root, env: aws_platform(root, env) is not None,
        keeps_upstream=lambda root, env: False,
    ),
    CloudDetector(
        name=DASH0_GCP,
        opt_out_variable=DASH0_GCP_RESOURCE_DETECTION,
        replaced_upstream=("gcp", "gcp_resource_detector"),
        platform_is_known=lambda root, env: (
            gcp_platform(root, env) in DETECTED_PLATFORMS
        ),
        keeps_upstream=lambda root, env: gcp_platform(root, env) == OUT_OF_SCOPE,
    ),
)

_ROOT = "/"
_OTEL = "otel"
_SERVICE_INSTANCE = "service_instance"
_ALL_DETECTORS = "*"
_DETECTOR_GROUP = "opentelemetry_resource_detector"
_DETECTORS_VARIABLE = OTEL_EXPERIMENTAL_RESOURCE_DETECTORS

_UNCHANGED = object()
# The variable's value before the distro dropped the upstream detectors from it.
_user_detectors = _UNCHANGED


def _enabled(detector):
    return detection_enabled(detector.opt_out_variable)


def _platform_is_known(detector):
    return detector.platform_is_known(_ROOT, environ)


def _keeps_upstream(detector):
    return detector.keeps_upstream(_ROOT, environ)


def _replaced_upstream():
    """Return each upstream detector name to replace, mapped to its cloud detector."""
    replaced = {}
    for detector in CLOUD_DETECTORS:
        try:
            if not _enabled(detector) or _keeps_upstream(detector):
                continue
        except Exception:  # pylint: disable=broad-except
            _logger.debug("dash0: checking %s failed", detector.name, exc_info=True)
            continue
        for name in detector.replaced_upstream:
            replaced[name] = detector
    return replaced


def _added_detectors():
    """Return the names of the cloud detectors that are on and see their platform."""
    added = []
    for detector in CLOUD_DETECTORS:
        try:
            if _enabled(detector) and _platform_is_known(detector):
                added.append(detector.name)
        except Exception:  # pylint: disable=broad-except
            _logger.debug("dash0: checking %s failed", detector.name, exc_info=True)
    return added


def _warn_replaced(where, name, detector):
    _logger.warning(
        "dash0: %s names the upstream %s resource detector; using %s in its"
        " place. Set %s=false to keep it.",
        where,
        name,
        detector.name,
        detector.opt_out_variable,
    )


def _warn_disabled_but_named(where, detector):
    _logger.warning(
        "dash0: %s names %s, but %s=false turns it off.",
        where,
        detector.name,
        detector.opt_out_variable,
    )


def _registered_detector_names():
    # Imported here, as the SDK does, so the common case skips the scan.
    from opentelemetry.util._importlib_metadata import entry_points

    return set(entry_points(group=_DETECTOR_GROUP).names)


def _expand_all_detectors(names, where, replaced):
    """Replace ``*`` with the detectors it stands for, as the SDK expands it.

    Only done when ``*`` would bring in an upstream detector in ``replaced``,
    so that it can be left out.
    """
    registered = _registered_detector_names()
    present = sorted(set(replaced) & registered)
    if not present:
        return names
    for name in present:
        _warn_replaced(where, name, replaced[name])
    own = {detector.name for detector in CLOUD_DETECTORS}
    expansion = sorted(
        registered - set(names) - {_OTEL, _SERVICE_INSTANCE} - own - set(replaced)
    )
    index = names.index(_ALL_DETECTORS)
    return names[:index] + expansion + names[index + 1 :]


def environment_resource_detectors(configured, added):
    """Return ``OTEL_EXPERIMENTAL_RESOURCE_DETECTORS`` with the cloud detectors placed.

    ``configured`` is the variable's value and ``added`` the names of the cloud
    detectors to add. A named cloud detector that is off is dropped with a
    warning. For each one that is on, the upstream detectors it replaces are
    dropped with a warning, and the ones in ``added`` go last, or just before
    ``otel`` when that is named, so ``OTEL_RESOURCE_ATTRIBUTES`` still wins.
    Returns ``None`` when the value needs no change.
    """
    where = _DETECTORS_VARIABLE
    names = [name.strip() for name in configured.split(",") if name.strip()]
    own = {detector.name: detector for detector in CLOUD_DETECTORS}
    replaced = _replaced_upstream()

    if _ALL_DETECTORS in names and replaced:
        names = _expand_all_detectors(names, where, replaced)
    kept = []
    for name in dict.fromkeys(names):
        if name in replaced:
            _warn_replaced(where, name, replaced[name])
        elif name in own:
            if not _enabled(own[name]):
                _warn_disabled_but_named(where, own[name])
        else:
            kept.append(name)
    position = kept.index(_OTEL) if _OTEL in kept else len(kept)
    kept[position:position] = [
        name for name in dict.fromkeys(added) if name in own and _enabled(own[name])
    ]
    if kept == names:
        return None
    return ",".join(kept)


def drop_replaced_upstream_detectors_from_environment():
    """Drop the detectors the cloud detectors replace from the detectors variable.

    Call it before anything imports the SDK's logs module, which builds a
    Resource from the variable at import time. A named cloud detector is
    dropped as well, so it runs only once, inside
    :func:`cloud_detectors_in_environment`, which also restores the user's
    value.
    """
    global _user_detectors
    previous = environ.get(_DETECTORS_VARIABLE)
    try:
        value = environment_resource_detectors(previous or "", ())
    except Exception:  # pylint: disable=broad-except
        _logger.debug("dash0: dropping upstream detectors failed", exc_info=True)
        return
    if value is not None:
        _user_detectors = previous
        environ[_DETECTORS_VARIABLE] = value


@contextmanager
def user_detectors_restored():
    """Restore the user's ``OTEL_EXPERIMENTAL_RESOURCE_DETECTORS`` on exit.

    That includes a value
    :func:`drop_replaced_upstream_detectors_from_environment` changed, so child
    processes started after SDK setup never inherit the change.
    """
    global _user_detectors
    current = environ.get(_DETECTORS_VARIABLE)
    original = current if _user_detectors is _UNCHANGED else _user_detectors
    _user_detectors = _UNCHANGED
    try:
        yield
    finally:
        if original is None:
            environ.pop(_DETECTORS_VARIABLE, None)
        else:
            environ[_DETECTORS_VARIABLE] = original


@contextmanager
def cloud_detectors_in_environment():
    """Add the cloud detectors to ``OTEL_EXPERIMENTAL_RESOURCE_DETECTORS`` in the block.

    The user's value comes back on exit, see :func:`user_detectors_restored`.
    """
    with user_detectors_restored():
        current = environ.get(_DETECTORS_VARIABLE)
        try:
            value = environment_resource_detectors(current or "", _added_detectors())
        except Exception:  # pylint: disable=broad-except
            _logger.debug("dash0: placing the cloud detectors failed", exc_info=True)
            value = None
        if value is not None:
            environ[_DETECTORS_VARIABLE] = value
        yield


def file_with_cloud_detectors(config):
    """Return the parsed configuration file with the cloud detectors in place.

    For each cloud detector that is on, the upstream entries it replaces under
    ``resource.detection/development.detectors`` are dropped with a warning,
    and one entry for it goes last, creating the blocks it needs. The file's
    own ``attributes`` and ``attributes_list`` still win, and its
    ``detection/development.attributes`` filter applies to the cloud detectors
    too. The configuration is changed in place; any error leaves it as it was.
    """
    try:
        _place_cloud_detectors_in_file(config)
    except Exception:  # pylint: disable=broad-except
        _logger.debug("dash0: placing the cloud detectors failed", exc_info=True)
    return config


def _place_cloud_detectors_in_file(config):
    # Imported here, as the SDK does, so the environment-variable path skips it.
    from opentelemetry.configuration.models import (
        ExperimentalResourceDetection,
        ExperimentalResourceDetector,
    )
    from opentelemetry.configuration.models import Resource as ResourceConfig

    where = "The configuration file"
    own = {detector.name: detector for detector in CLOUD_DETECTORS}
    replaced = _replaced_upstream()
    resource = config.resource
    detection = resource.detection_development if resource is not None else None
    entries = (detection.detectors if detection is not None else None) or []

    kept = []
    changed = False
    for entry in entries:
        for name in list(entry.additional_properties):
            if name in own:
                if not _enabled(own[name]):
                    _warn_disabled_but_named(where, own[name])
            elif name in replaced:
                _warn_replaced(where, name, replaced[name])
            else:
                continue
            del entry.additional_properties[name]
            changed = True
        if _names_a_detector(entry):
            kept.append(entry)

    for name in _added_detectors():
        entry = ExperimentalResourceDetector()
        entry.additional_properties[name] = None
        kept.append(entry)
        changed = True
    if not changed:
        return

    if resource is None:
        resource = config.resource = ResourceConfig()
    if detection is None:
        detection = resource.detection_development = ExperimentalResourceDetection()
    detection.detectors = kept


def _names_a_detector(entry):
    return bool(entry.additional_properties) or any(
        getattr(entry, field.name) is not None for field in fields(entry) if field.init
    )
