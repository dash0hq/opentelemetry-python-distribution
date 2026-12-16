"""HTTP requests to the link-local cloud metadata endpoints.

Requests bypass any configured proxy, because the endpoints are link-local,
and are never retried.
"""

from time import monotonic
from urllib.request import ProxyHandler, Request, build_opener


def link_local_opener():
    """Return a URL opener that ignores the proxy variables."""
    return build_opener(ProxyHandler({}))


def metadata_request(
    opener, method, url, headers, deadline, required_response_headers=None
):
    """Return the body of one request that has to finish before ``deadline``.

    ``deadline`` is a :func:`time.monotonic` value. Raise on a non-2xx status,
    on a response that lacks one of ``required_response_headers`` with the
    given value, or when no time is left.
    """
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise TimeoutError(f"no time left for {method} {url}")
    with opener.open(
        Request(url, headers=headers, method=method), timeout=remaining
    ) as response:
        for name, value in (required_response_headers or {}).items():
            if response.headers.get(name) != value:
                raise ValueError(f"{method} {url} answered without {name}: {value}")
        return response.read().decode("utf8")
