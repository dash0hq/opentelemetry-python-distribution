"""HTTP client for the GCP metadata server.

Detection runs synchronously at startup, so one lookup sends one ``GET`` per
path, all at once, under one deadline that covers all of them. Nothing is
retried.
"""

from threading import Lock, Thread
from time import monotonic

from .metadata_http import link_local_opener, metadata_request

METADATA_TIMEOUT_SECONDS = 1.0
"""Deadline for all calls of one lookup together.

A request measured 0.5 to 6 ms on Compute Engine and Cloud Run, from a
container on a VM included.
"""

_FLAVOR = {"Metadata-Flavor": "Google"}


class HttpGcpMetadataClient:
    """Fetch paths from the GCP metadata server over HTTP."""

    def __init__(self, timeout=METADATA_TIMEOUT_SECONDS):
        self._timeout = timeout
        self._opener = link_local_opener()

    def get(self, base_url, paths):
        """Return the trimmed body of each path, relative to ``/computeMetadata/v1/``.

        A path is left out when its call fails, runs past the deadline, answers
        without ``Metadata-Flavor: Google`` or with an empty body.
        """
        deadline = monotonic() + self._timeout
        answers = {}
        lock = Lock()

        def fetch(path):
            try:
                body = metadata_request(
                    self._opener,
                    "GET",
                    f"{base_url}/computeMetadata/v1/{path}",
                    _FLAVOR,
                    deadline,
                    _FLAVOR,
                ).strip()
            except Exception:  # pylint: disable=broad-except
                return
            if body:
                with lock:
                    answers[path] = body

        # Daemon threads, so a call that outlives the deadline never delays exit.
        threads = [
            Thread(target=fetch, args=(path,), name="dash0-gcp-metadata", daemon=True)
            for path in paths
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(max(0.0, deadline - monotonic()))
        with lock:
            return dict(answers)
