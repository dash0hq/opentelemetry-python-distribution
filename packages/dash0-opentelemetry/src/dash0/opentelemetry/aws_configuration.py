"""Place ``dash0_aws`` among the SDK's resource detectors on both configuration paths.

``dash0_aws`` runs by default, after every other detector, without being named
in ``OTEL_EXPERIMENTAL_RESOURCE_DETECTORS`` or a configuration file. It is only
added where local state shows ECS or EC2, so elsewhere the SDK resolves no
extra detector. While it is on, it takes the place of the upstream
``aws_ec2``, ``aws_ecs`` and ``aws_eks`` detectors. ``aws_lambda`` and
``aws_elastic_beanstalk`` stay.

``DASH0_AWS_RESOURCE_DETECTION=false`` turns it off: nothing is added, the
upstream detectors stay as configured, and a ``dash0_aws`` entry is dropped.
"""

from contextlib import contextmanager
from dataclasses import fields
from logging import getLogger
from os import environ

from opentelemetry.sdk.environment_variables import (
    OTEL_EXPERIMENTAL_RESOURCE_DETECTORS,
)

from ._environment_variables import DASH0_AWS_RESOURCE_DETECTION
from .aws_detection import aws_platform
from .settings import aws_detection_enabled

_logger = getLogger(__name__)

DASH0_AWS = "dash0_aws"

REPLACED_UPSTREAM_DETECTORS = ("aws_ec2", "aws_ecs", "aws_eks")

_OTEL = "otel"
_SERVICE_INSTANCE = "service_instance"
_ALL_DETECTORS = "*"
_DETECTOR_GROUP = "opentelemetry_resource_detector"
_DETECTORS_VARIABLE = OTEL_EXPERIMENTAL_RESOURCE_DETECTORS

_UNCHANGED = object()
# The variable's value before the distro dropped the upstream detectors from it.
_user_detectors = _UNCHANGED


def _platform_is_known():
    return aws_platform("/", environ) is not None


def _warn_replaced(where, name):
    _logger.warning(
        "dash0: %s names the upstream %s resource detector; using %s in its"
        " place. Set %s=false to keep it.",
        where,
        name,
        DASH0_AWS,
        DASH0_AWS_RESOURCE_DETECTION,
    )


def _warn_disabled_but_named(where):
    _logger.warning(
        "dash0: %s names %s, but %s=false turns it off.",
        where,
        DASH0_AWS,
        DASH0_AWS_RESOURCE_DETECTION,
    )


def _registered_detector_names():
    # Imported here, as the SDK does, so the common case skips the scan.
    from opentelemetry.util._importlib_metadata import entry_points

    return set(entry_points(group=_DETECTOR_GROUP).names)


def _expand_all_detectors(names, where):
    """Replace ``*`` with the detectors it stands for, as the SDK expands it.

    Only done when ``*`` would bring in an upstream detector that ``dash0_aws``
    replaces, so that it can be left out.
    """
    registered = _registered_detector_names()
    replaced = sorted(set(REPLACED_UPSTREAM_DETECTORS) & registered)
    if not replaced:
        return names
    for name in replaced:
        _warn_replaced(where, name)
    expansion = sorted(
        registered
        - set(names)
        - {_OTEL, _SERVICE_INSTANCE, DASH0_AWS, *REPLACED_UPSTREAM_DETECTORS}
    )
    index = names.index(_ALL_DETECTORS)
    return names[:index] + expansion + names[index + 1 :]


def environment_resource_detectors(configured, add_dash0_aws):
    """Return ``OTEL_EXPERIMENTAL_RESOURCE_DETECTORS`` with ``dash0_aws`` in place.

    ``configured`` is the variable's value. While AWS detection is on, the
    upstream EC2, ECS and EKS detectors are dropped with a warning, and
    ``dash0_aws`` goes last, or just before ``otel`` when that is named, so
    ``OTEL_RESOURCE_ATTRIBUTES`` still wins. ``add_dash0_aws`` decides whether
    it is added at all. Returns ``None`` when the value needs no change.
    """
    where = _DETECTORS_VARIABLE
    names = [name.strip() for name in configured.split(",") if name.strip()]

    if not aws_detection_enabled():
        if DASH0_AWS not in names:
            return None
        _warn_disabled_but_named(where)
        return ",".join(name for name in names if name != DASH0_AWS)

    if _ALL_DETECTORS in names:
        names = _expand_all_detectors(names, where)
    kept = []
    for name in dict.fromkeys(names):
        if name in REPLACED_UPSTREAM_DETECTORS:
            _warn_replaced(where, name)
        elif name != DASH0_AWS:
            kept.append(name)
    if add_dash0_aws:
        position = kept.index(_OTEL) if _OTEL in kept else len(kept)
        kept.insert(position, DASH0_AWS)
    if kept == names:
        return None
    return ",".join(kept)


def drop_upstream_aws_detectors_from_environment():
    """Drop the detectors ``dash0_aws`` replaces from the detectors variable.

    Call it before anything imports the SDK's logs module, which builds a
    Resource from the variable at import time. A named ``dash0_aws`` is
    dropped as well, so it runs only once, inside
    :func:`dash0_aws_in_environment`, which also restores the user's value.
    """
    global _user_detectors
    previous = environ.get(_DETECTORS_VARIABLE)
    try:
        value = environment_resource_detectors(previous or "", False)
    except Exception:  # pylint: disable=broad-except
        _logger.debug("dash0: dropping upstream AWS detectors failed", exc_info=True)
        return
    if value is not None:
        _user_detectors = previous
        environ[_DETECTORS_VARIABLE] = value


@contextmanager
def user_detectors_restored():
    """Restore the user's ``OTEL_EXPERIMENTAL_RESOURCE_DETECTORS`` on exit.

    That includes a value :func:`drop_upstream_aws_detectors_from_environment`
    changed, so child processes started after SDK setup never inherit the
    change.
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
def dash0_aws_in_environment():
    """Set ``OTEL_EXPERIMENTAL_RESOURCE_DETECTORS`` for ``dash0_aws`` inside the block.

    The user's value comes back on exit, see :func:`user_detectors_restored`.
    """
    with user_detectors_restored():
        current = environ.get(_DETECTORS_VARIABLE)
        try:
            add = aws_detection_enabled() and _platform_is_known()
            value = environment_resource_detectors(current or "", add)
        except Exception:  # pylint: disable=broad-except
            _logger.debug("dash0: placing %s failed", DASH0_AWS, exc_info=True)
            value = None
        if value is not None:
            environ[_DETECTORS_VARIABLE] = value
        yield


def file_with_dash0_aws(config):
    """Return the parsed configuration file with ``dash0_aws`` in place.

    While AWS detection is on, the upstream EC2, ECS and EKS entries under
    ``resource.detection/development.detectors`` are dropped with a warning,
    and one ``dash0_aws`` entry goes last, creating the blocks it needs. The
    file's own ``attributes`` and ``attributes_list`` still win, and its
    ``detection/development.attributes`` filter applies to ``dash0_aws`` too.
    The configuration is changed in place; any error leaves it as it was.
    """
    try:
        _place_dash0_aws_in_file(config)
    except Exception:  # pylint: disable=broad-except
        _logger.debug("dash0: placing %s failed", DASH0_AWS, exc_info=True)
    return config


def _place_dash0_aws_in_file(config):
    # Imported here, as the SDK does, so the environment-variable path skips it.
    from opentelemetry.configuration.models import (
        ExperimentalResourceDetection,
        ExperimentalResourceDetector,
    )
    from opentelemetry.configuration.models import Resource as ResourceConfig

    where = "The configuration file"
    enabled = aws_detection_enabled()
    resource = config.resource
    detection = resource.detection_development if resource is not None else None
    entries = (detection.detectors if detection is not None else None) or []

    kept = []
    changed = False
    for entry in entries:
        for name in list(entry.additional_properties):
            if name == DASH0_AWS:
                if not enabled:
                    _warn_disabled_but_named(where)
            elif enabled and name in REPLACED_UPSTREAM_DETECTORS:
                _warn_replaced(where, name)
            else:
                continue
            del entry.additional_properties[name]
            changed = True
        if _names_a_detector(entry):
            kept.append(entry)

    if enabled and _platform_is_known():
        entry = ExperimentalResourceDetector()
        entry.additional_properties[DASH0_AWS] = None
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
