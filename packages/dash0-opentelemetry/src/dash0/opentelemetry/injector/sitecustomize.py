# -*- coding: utf-8 -*-
# Bootstrap script for injector-based activation of the Dash0 OpenTelemetry distribution for Python.
#
# This file ships inside the dash0-opentelemetry wheel, but it is not meant to be imported from its packaged
# location (importing it executes it). Consumers that build an injectable tree — such as the dash0-operator's
# instrumentation image build — install the distribution into a self-contained directory
# (`pip install --target <dir> dash0-opentelemetry`) and copy this file from its packaged location to
# `<dir>/sitecustomize.py`. The OpenTelemetry injector (https://github.com/open-telemetry/opentelemetry-injector) then
# prepends `<dir>` to the PYTHONPATH environment variable of the processes to instrument, so that Python's `site`
# machinery imports this script on interpreter startup. The script initializes the OpenTelemetry
# auto-instrumentation after a set of safety checks, and deactivates itself (also for child processes) when any of
# them fails.
#
# The dependency-conflict check reads `<dir>/all-dependencies.txt`, a flattened list of every requirement of the
# injected tree (one PEP 508 requirement per line). The consumer generates that file when building `<dir>`; the
# dash0-operator does so with pipdeptree (see images/instrumentation/python/extract-flattened-requirements.sh in the
# dash0-operator repository).
#
# IMPORTANT: This file must be valid Python 2.7+. The injector prepends its directory to the PYTHONPATH of any Python
# process, including processes running interpreters this distribution does not support; this script must at least
# parse there, so it can deactivate itself gracefully instead of crashing the process. The PEP-263 encoding
# declaration above must stay on the first or second line: without it, Python 2.7 rejects the file's non-ASCII
# characters at parse time.

from os import environ, pathsep
from os.path import dirname, join, normpath
# sys is imported as a module, unlike everything else here, because
# _log_cannot_auto_instrument_warning probes it with hasattr: sys.argv is absent
# under some embedded interpreters, where "from sys import argv" would raise at
# import time instead of letting the diagnostic degrade.
import sys
from sys import path, version, version_info, stderr

required_python_major_version = 3
minimum_python_minor_version = 10

# Packages of the OpenTelemetry API layer. Applications legitimately depend on them for manual instrumentation
# without being auto-instrumented, so finding them in the application does not indicate double instrumentation.
# (Version conflicts with them are still caught by the dependency conflict check.)
# Spelled in PEP 503 canonical form, because that is what every name is
# normalized to before it is compared against this list.
double_instrumentation_check_excluded_packages = [
    "opentelemetry-api",
    "opentelemetry-semantic-conventions",
]

# The pure-Python (pyproto) packages this distribution ships are published under
# Dash0-owned distribution names while deliberately keeping the upstream import
# paths and entry points. What breaks a process is two distributions owning the
# same import path, not two sharing a distribution name, so matching the
# application against the shipped names alone cannot see the case this check
# exists for: an application with opentelemetry-exporter-otlp-proto-grpc
# installed ends up with two distributions providing
# opentelemetry.exporter.otlp.proto.grpc and two entry points named
# otlp_proto_grpc, and which one wins depends on sys.path order.
#
# Keyed by the shipped distribution name, listing the upstream distributions it
# stands in for. Keep this in step with the packages/ directory.
upstream_packages_shadowed_by_shipped_packages = {
    "dash0-opentelemetry-pyproto": [
        "opentelemetry-proto",
    ],
    "dash0-opentelemetry-exporter-otlp-pyproto-common": [
        "opentelemetry-exporter-otlp-proto-common",
    ],
    "dash0-opentelemetry-exporter-otlp-pyproto-grpc": [
        "opentelemetry-exporter-otlp-proto-grpc",
        # The meta package pulls in both transports, so finding it means the
        # upstream exporters are installed alongside ours.
        "opentelemetry-exporter-otlp",
    ],
    "dash0-opentelemetry-exporter-otlp-pyproto-http": [
        "opentelemetry-exporter-otlp-proto-http",
        "opentelemetry-exporter-otlp",
    ],
}

# The levels OTEL_INJECTOR_LOG_LEVEL accepts, mapped to the numbers the standard
# logging module uses. Spelled out rather than read from logging: the injector
# prepends this file to every Python process on the host, so importing logging
# here would cost every one of them, and these are logging's documented
# constants, fixed by its own API.
log_level_by_name = {
    "critical": 50,
    "error": 40,
    "warn": 30,
    "warning": 30,
    "info": 20,
    "debug": 10,
}

# A warning is the only report an operator gets when a guard deactivates the
# distribution, so no configured level may silence one. A level above WARNING is
# accepted and clamped to it rather than honoured literally.
default_log_level = log_level_by_name["warning"]

# An unrecognized value is kept to be reported rather than quietly meaning
# "off", which is what made this variable read as a boolean: only the exact
# lowercase string "debug" did anything, so DEBUG, info and warning all produced
# silence with nothing to explain it.
configured_log_level = environ.get("OTEL_INJECTOR_LOG_LEVEL")
if configured_log_level is None or not configured_log_level.strip():
    injector_log_level = default_log_level
    unrecognized_log_level = None
else:
    matched_log_level = log_level_by_name.get(configured_log_level.strip().lower())
    if matched_log_level is None:
        injector_log_level = default_log_level
        unrecognized_log_level = configured_log_level
    else:
        injector_log_level = min(matched_log_level, default_log_level)
        unrecognized_log_level = None

# Kept as its own name because it guards more than the level: it is what stops a
# process that is not running in debug from building the diagnostics at all.
debug_enabled = injector_log_level <= log_level_by_name["debug"]


def _log_as_json_to_stderr(level, message):
    from json import dumps

    log_body = {"level": level, "message": message, "logger_name": "dash0"}
    if level == "warn":
        # All warnings are Dash0 telemetry collection issues, hence adding the respective marker.
        log_body["dash0.monitoring.telemetry_collection_issue"] = True
    line = dumps(log_body)

    # stderr is bound at module load, so a later replacement cannot silence the
    # diagnostics. It can be None (daemons, pythonw) or already closed:
    # print(file=None) falls through to sys.stdout, which corrupts any program
    # whose stdout is its actual output (a CLI in a pipeline, a language server,
    # anything speaking a protocol there), and a write to a closed descriptor
    # raises, which would escape into interpreter start-up. A diagnostic that
    # cannot be written must fail silently instead.
    if stderr is None:
        return
    try:
        stderr.write(line + "\n")
        stderr.flush()
    except Exception:
        pass


def _log_warn(message):
    _log_as_json_to_stderr("warn", message)


def _log_debug(message):
    if debug_enabled:
        _log_as_json_to_stderr("debug", message)


if unrecognized_log_level is not None:
    # Reported rather than silently treated as "off". This is the variable an
    # operator reaches for to make the distribution explain itself, so answering
    # a typo with silence leaves them unable to tell a rejected value from a
    # working one that had nothing to say.
    _log_warn(
        "OTEL_INJECTOR_LOG_LEVEL='{}' is not a level; using warning. "
        "Supported levels: {}.".format(
            unrecognized_log_level, ", ".join(sorted(log_level_by_name))))

_log_debug("running sitecustomize.py")
_log_debug("PYTHONPATH: {}".format(environ.get("PYTHONPATH")))


def _log_cannot_auto_instrument_warning(reason):
    if hasattr(sys, "argv"):
        # If sys.argv is available, add the full command line (" ".join(sys.argv)) to the log message, so users know
        # which Python process this is about.
        _log_warn("cannot auto-instrument Python process: {} [{}]".format(reason, " ".join(sys.argv)))
    else:
        _log_warn("cannot auto-instrument Python process: {}".format(reason))


def _self_deactivate(current_site):
    # Starting child processes is quite common in Python (e.g. gunicorn etc.), and in particular, the OpenTelemetry
    # instrumentation wrapper (e.g. opentelemetry-instrument python app.py, see
    # https://opentelemetry.io/docs/zero-code/python) does this. When self-deactivating, we need to make sure that we
    # do not only self-deactivate for the current process but also directly deactivate the OpenTelemetry injector's
    # auto-instrumentation for Python for child processes.
    # Failing to do so, in particular when the application is already instrumented with the opentelemetry-instrument
    # wrapper, might crash the child process in case of conflicting opentelemetry-* dependency versions. The reason is
    # that the child process started by opentelemetry-instrument will run e.g.
    # https://github.com/open-telemetry/opentelemetry-python-contrib/blob/v0.53b0/opentelemetry-instrumentation/src/opentelemetry/instrumentation/auto_instrumentation/_load.py
    # in the version brought in by the application. But _load.py then loads other opentelemetry-* dependencies from
    # /__otel_auto_instrumentation/agents/python/glibc/opentelemetry/instrumentation/auto_instrumentation/_load.py,
    # that is, from the packages that we provide. This happens _before_ this sitecustomize.py script runs in the child
    # process. Hence, we cannot rely on sitecustomize.py to self-deactivate in the child process, but must enforce
    # self-deactivation via environment variables.

    # Remove this site from PYTHONPATH so child processes do not attempt to load packages from us. PYTHONPATH entries
    # are separated by pathsep (":" on POSIX).
    normalized_site = normpath(current_site)
    current_pythonpath = environ.get("PYTHONPATH", "")
    pythonpath_entries = [
        entry for entry in current_pythonpath.split(pathsep)
        if normpath(entry) != normalized_site
    ]
    new_pythonpath = pathsep.join(pythonpath_entries)
    _log_debug('setting PYTHONPATH in _self_deactivate: "{}"'.format(new_pythonpath))
    environ["PYTHONPATH"] = new_pythonpath

    # The OpenTelemetry injector will also run for child processes, and it would bring back the PYTHONPATH modification
    # which we have just removed. Instruct it to not do that by disabling Python auto-instrumentation.
    _log_debug("clearing PYTHON_AUTO_INSTRUMENTATION_AGENT_PATH_PREFIX in _self_deactivate")
    environ["PYTHON_AUTO_INSTRUMENTATION_AGENT_PATH_PREFIX"] = ""

    # Remove this site from the _current_ Python process, so our packages do not interfere with the application's
    # dependencies. Filtered rather than removed: path.remove() drops only the
    # first occurrence, so a site listed twice would stay half-active.
    path[:] = [entry for entry in path if normpath(entry) != normalized_site]


def _normalized_package_name(name):
    # PEP 503: runs of "-", "_" and "." collapse to a single "-", lowercased.
    # importlib.metadata normalizes the name a distribution is looked up *by*,
    # but distributions() reports the Name each package declared, verbatim, and
    # non-canonical spellings are ordinary in the wild (PyYAML,
    # typing_extensions, ruamel.yaml). Lowercasing alone therefore does not make
    # two spellings of the same distribution compare equal.
    #
    # re is imported here rather than at module scope: the injector prepends this
    # file to every Python process on the host, and re is not loaded at that
    # point on any supported interpreter. Both callers import importlib.metadata,
    # which pulls in re itself, so by the time this runs the import is free.
    from re import sub as re_sub
    return re_sub(r"[-_.]+", "-", name).lower()


def _shipped_opentelemetry_package_names(current_site):
    # The OpenTelemetry packages this distribution ships: the injected tree at current_site is exactly the pinned
    # dependency closure of dash0-opentelemetry (see its pyproject.toml), so enumerate the packages installed
    # there instead of maintaining a hardcoded list. Only the OpenTelemetry-related packages count for the double
    # instrumentation check; overlap on the general-purpose support packages we also ship (wrapt, psutil, ...) is
    # common and is handled by the dependency version conflict check instead.
    import importlib.metadata
    names = set()
    for dist in importlib.metadata.distributions(path=[current_site]):
        try:
            name = dist.metadata["Name"]
        except Exception as e:
            # importlib.metadata decodes METADATA as UTF-8, and a distribution
            # whose file is not valid UTF-8 raises here; a Latin-1 author field
            # written by older tooling is the usual cause. Skip that one
            # distribution rather than letting it abort the whole scan.
            _log_warn(
                "cannot read the metadata of a distribution in the injected tree, so it "
                "cannot be counted as shipped; skipping it: {}: {}".format(
                    type(e).__name__, e))
            continue
        if name is None:
            continue
        name = _normalized_package_name(name)
        if name in double_instrumentation_check_excluded_packages:
            continue
        if name.startswith(("opentelemetry-", "dash0-")):
            names.add(name)
            # Also look for the upstream distributions this one shadows, which
            # own the same import paths under different distribution names.
            names.update(upstream_packages_shadowed_by_shipped_packages.get(name, ()))
    return names


def _check_for_double_instrumentation(current_site):
    import importlib.metadata
    packages_we_ship = _shipped_opentelemetry_package_names(current_site)
    offending_packages = []
    for dist in importlib.metadata.distributions():
        # The location is read before the metadata because it is path
        # arithmetic that does not touch METADATA, so it is still available to
        # describe a distribution whose name turns out not to be readable.
        location = "an unknown location"
        try:
            location = str(dist.locate_file(""))
            name = dist.metadata["Name"]
            version = dist.version
        except Exception as e:
            # A package that has nothing to do with OpenTelemetry must not be
            # able to deactivate auto-instrumentation for the whole process,
            # which is what aborting this scan amounted to.
            _log_warn(
                "cannot read the metadata of the distribution installed in {}, so it "
                "cannot be checked for double instrumentation; skipping it: {}: {}".format(
                    location, type(e).__name__, e))
            continue
        if name is not None and _normalized_package_name(name) in packages_we_ship:
            # The operator reading the deactivation message has to find and
            # remove this package, so name it with its version and its install
            # directory rather than only a .dist-info path. locate_file("") is
            # abstract on Distribution and therefore resolves for any finder,
            # while _path is private and exists only on the path-based one, so
            # any other finder raised AttributeError here.
            offending_packages.append(
                "{} {} ({})".format(name, version, location))
    if offending_packages:
        _self_deactivate(current_site)
        _log_cannot_auto_instrument_warning(
            "The application has OpenTelemetry dependencies which indicate that it is already instrumented. The " +
            "following problematic dependencies have been found: {}. ".format(", ".join(offending_packages)) +
            "Skipping the Dash0 Python auto-instrumentation to avoid double instrumentation. Remove the mentioned "
            "dependencies and make sure the opentelemetry-instrument wrapper executable is not used if you want to " +
            "use Dash0's Python auto-instrumentation")
        return True
    return False


def _read_all_dependencies():
    """Read all flattened dependencies from all-dependencies.txt. Returns list of requirement strings or None on error."""
    dependencies_file = join(dirname(__file__), "all-dependencies.txt")
    requirements_to_check = []
    try:
        # Decoded as UTF-8 explicitly rather than in whatever the locale says.
        # This file ships inside the wheel, so its encoding is a property of the
        # package and not of the process that happens to be reading it: a C
        # locale with PEP 538 coercion disabled decodes as ASCII, which would
        # make the same tree readable in one process and not in the next.
        with open(dependencies_file, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                # Skip empty lines and comments
                if not line or line.startswith("#"):
                    continue
                requirements_to_check.append(line)
        return requirements_to_check
    except (OSError, UnicodeDecodeError):
        # A manifest that cannot be decoded is as unusable as one that cannot be
        # opened, and the caller already turns None into a deactivation that
        # names this file. Without UnicodeDecodeError here it would propagate
        # out of import_distro() instead.
        return None


def _check_dependency_version_conflict(req_string, version_conflicts):
    """Check for dependency version conflict for a given requirement.

    Args:
        req_string: Requirement string (e.g., "package-name >=1.0.0")
        version_conflicts: Dictionary to accumulate version conflicts (modified in place)
    """
    import importlib.metadata
    # _packaging is a vendored, dependency-free copy of the packaging subset we
    # need. TO BE REMOVED: once opentelemetry-instrumentation ships the same
    # local implementation (opentelemetry.instrumentation._packaging) in a
    # release this distribution pins, import Requirement/Version from there and
    # delete the vendored copy. See dash0/opentelemetry/injector/_packaging.
    from dash0.opentelemetry.injector._packaging.requirements import Requirement
    from dash0.opentelemetry.injector._packaging.version import Version

    _log_debug("_check_dependency_version_conflict({})".format(req_string))
    # An exception escaping this module aborts no application, but it does print
    # a traceback on every process start, so a parse failure must never
    # propagate. Unparsable input makes a requirement unverifiable, not
    # conflicting, so it is warned about and skipped.
    try:
        req = Requirement(req_string)
    except Exception as e:
        _log_warn(
            "cannot parse requirement '{}' from all-dependencies.txt; skipping its "
            "dependency-conflict check: {}: {}".format(
                req_string, type(e).__name__, e))
        return

    # Skip extras/markers for simplicity in conflict detection. A marker that
    # cannot be evaluated leaves the requirement unverifiable, like an
    # unparsable line: warn about it and skip the requirement instead of
    # letting the exception deactivate the whole distribution.
    if req.marker:
        try:
            if not req.marker.evaluate():
                return
        except Exception as e:
            _log_warn(
                "cannot evaluate the marker of requirement '{}' from "
                "all-dependencies.txt; skipping its dependency-conflict check: "
                "{}: {}".format(req_string, type(e).__name__, e))
            return

    if req.name == "pip":
        # A lot of applications depend on pip implicitly, without actually importing it, ignore pip for the dependency
        # conflict check.
        return

    try:
        installed_distribution = importlib.metadata.distribution(req.name)
    except importlib.metadata.PackageNotFoundError:
        _log_debug("adding version error for {}".format(req.name))
        version_conflicts[req.name] = {"error": "required package not found"}
        return

    # Read the version out once, before parsing it. distribution() above is lazy
    # and does not touch METADATA, so an unreadable file surfaces here rather
    # than above, and holding the value in a local is what lets the parse
    # handler below quote it without going back to the attribute that failed.
    try:
        installed_version_string = installed_distribution.version
    except Exception as e:
        _log_warn(
            "cannot read the installed version of package '{}'; skipping its "
            "dependency-conflict check: {}: {}".format(
                req.name, type(e).__name__, e))
        return

    # Distributions patched by Linux distributors can carry versions that do not
    # parse as PEP 440, and metadata may lack a version entirely.
    try:
        installed_version = Version(installed_version_string)
    except Exception as e:
        _log_warn(
            "cannot parse the installed version '{}' of package '{}'; skipping its "
            "dependency-conflict check: {}: {}".format(
                installed_version_string, req.name, type(e).__name__, e))
        return

    _log_debug("installed_version: {}".format(installed_version))

    # Check if installed version satisfies the requirement. Use
    # SpecifierSet.contains() rather than the `in` operator: the vendored
    # _packaging specifiers deliberately do not implement __contains__. A
    # specifier that cannot be evaluated is warned about and skipped, like an
    # unparsable line, rather than escaping out of import_distro().
    try:
        conflict = bool(req.specifier) and not req.specifier.contains(
            installed_version
        )
    except Exception as e:
        _log_warn(
            "cannot evaluate the version specifier of requirement '{}' from "
            "all-dependencies.txt; skipping its dependency-conflict check: "
            "{}: {}".format(req_string, type(e).__name__, e))
        return
    if conflict:
        _log_debug("adding version conflict for {}".format(req.name))
        version_conflicts[req.name] = {
            "version_required": str(req.specifier),
            "version_found": str(installed_version),
        }


def import_distro():
    _log_debug("checking Python version")
    current_site = dirname(__file__)

    # We cannot use `sys.version_info.major` or other named attributes, as they only got introduced only in Python 3.1.
    if version_info[0] != required_python_major_version or version_info[1] < minimum_python_minor_version:
        _self_deactivate(current_site)
        _log_cannot_auto_instrument_warning("unsupported Python version: {}".format(version))
        return
    _log_debug("found eligible Python version: {}".format(version_info))

    # The Dash0 Python distribution requires DASH0_OTEL_COLLECTOR_BASE_URL to activate and derives its OTLP endpoint
    # from it. The Dash0 operator sets OTEL_EXPORTER_OTLP_ENDPOINT; bridge it here so the distribution activates
    # without requiring operator-side changes.
    if not environ.get("DASH0_OTEL_COLLECTOR_BASE_URL"):
        otlp_endpoint = environ.get("OTEL_EXPORTER_OTLP_ENDPOINT")
        if otlp_endpoint:
            _log_debug("bridging OTEL_EXPORTER_OTLP_ENDPOINT to DASH0_OTEL_COLLECTOR_BASE_URL: {}".format(otlp_endpoint))
            environ["DASH0_OTEL_COLLECTOR_BASE_URL"] = otlp_endpoint

    _log_debug("checking for double instrumentation")

    # Temporarily remove this site to be able to check for problematic dependencies in all other available sites.
    # Without the current site it is easier to differentiate between "our" dependencies and dependencies brought in by
    # the application under monitoring.
    # Maintenance note: After checking for double instrumentation scenarios, we add back the current site, via
    # path.append(current_site). The remove here together with the append also deliberately reorders sys.path to put
    # this site last, before evaluating conflicting dependency versions. See below for more details on that.
    normalized_site = normpath(current_site)
    path[:] = [entry for entry in path if normpath(entry) != normalized_site]

    if _check_for_double_instrumentation(current_site):
        return

    _log_debug("no double instrumentation detected")
    _log_debug("checking for dependency conflicts")

    # This "path.append(current_site)" together with "path.remove(current_site)" executed a couple of lines above
    # effectively reorders sys.path to put this site last. This is necessary to evaluate potential conflicting
    # dependency versions.
    #
    # We will leave this reordering in effect when importing and initializing opentelemetry.instrumentation. Since we
    # have already ruled out dependency conflicts, the order should not matter, but with this re-ordering we make sure
    # the application's package versions will win over the package versions we bring (in case there are overlapping
    # dependencies).
    path.append(current_site)

    version_conflicts = {}
    requirements_to_check = _read_all_dependencies()
    if requirements_to_check is None:
        _self_deactivate(current_site)
        _log_cannot_auto_instrument_warning("cannot read all-dependencies.txt for dependency conflict checking")
        return

    # Every requirement is checked, not only up to the first conflict. An
    # operator whose application conflicts with three of the injected packages
    # otherwise fixes the one named, redeploys, waits for the process to start,
    # and is told about the second, paying a deployment per round trip. This
    # runs only on the failing path and costs one importlib.metadata lookup per
    # entry, in a process that is about to deactivate anyway.
    for req_string in requirements_to_check:
        _check_dependency_version_conflict(req_string, version_conflicts)

    if not version_conflicts:
        try:
            _log_debug("importing and initializing the Python auto-instrumentation now")
            from opentelemetry.instrumentation import auto_instrumentation
            # swallow_exceptions=False is what makes the handler below reachable.
            # initialize() defaults to logging any failure of the distro, the
            # configurators, or the instrumentors and returning normally, which
            # would leave this site activated around an SDK that never
            # initialized: no telemetry, no message from us, and every child
            # process repeating it. The parameter exists since
            # opentelemetry-instrumentation 0.55b0, and this distribution pins
            # 0.65b0.
            auto_instrumentation.initialize(swallow_exceptions=False)
            # The Dash0 configurator catches its own failure, raise it here so
            # this script still deactivates and logs why. The module is looked
            # up instead of imported, it is absent if the Dash0 distro did not
            # load.
            configurator = sys.modules.get("dash0.opentelemetry.configurator")
            if configurator is not None and configurator.sdk_configuration_error() is not None:
                raise configurator.sdk_configuration_error()
        except Exception as e:
            _self_deactivate(current_site)
            _log_cannot_auto_instrument_warning(
                "error when importing/initializing the Python OpenTelemetry auto-instrumentation: {}: {}".format(
                    type(e).__name__, e))
    else:
        # Remove this site for good, we do not want to trigger dependency conflict issues.
        _self_deactivate(current_site)
        # The accumulated dict used to be interpolated with its repr, which put a
        # Python literal into a log line an operator has to read, and put its single
        # quotes inside the JSON message field. Sorted by name, so the same set of
        # conflicts always reads the same way.
        descriptions = []
        for name in sorted(version_conflicts):
            conflict = version_conflicts[name]
            if "error" in conflict:
                descriptions.append("{} ({})".format(name, conflict["error"]))
            else:
                descriptions.append("{} (requires {}, found {})".format(
                    name, conflict["version_required"], conflict["version_found"]))
        _log_cannot_auto_instrument_warning(
            "dependency conflicts: {}".format("; ".join(descriptions)))


# Every guard above exists to leave the process in a known state, and an
# exception escaping import_distro() is the one path that leaves it in the state
# they prevent: the site still on PYTHONPATH and the injector prefix still set,
# so every child process that execs an interpreter retries the same failure,
# while site.execsitecustomize() reports a single line that does not name this
# distribution and carries no traceback unless PYTHONVERBOSE is set.
try:
    import_distro()
except Exception as unexpected_error:
    # Reporting comes first: if _self_deactivate is the step that fails, the
    # operator still gets the diagnostic instead of a silent process.
    try:
        _log_cannot_auto_instrument_warning(
            "unexpected error while deciding whether to auto-instrument: {}: {}".format(
                type(unexpected_error).__name__, unexpected_error))
    except Exception:
        pass
    try:
        # The reporting is itself guarded, because the step that failed can be
        # the one that reports.
        _self_deactivate(dirname(__file__))
    except Exception:
        pass
