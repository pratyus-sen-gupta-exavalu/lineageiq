import logging

import requests

from .constants import _INSTANCE_REQUEST_TIMEOUT

_logger = logging.getLogger(__name__)


def _get(d, key, default=""):
    return d.get(key, default) if isinstance(d, dict) else getattr(d, key, default)


def _instance_request(method, url, **kwargs):
    """Run a request that makes MicroStrategy execute a report/dossier/document/cube
    query server-side (an "instances" POST, or the per-visualization GET that
    executes it). One retry absorbs a transient server-busy blip; a second timeout
    is treated as a real failure and propagates to the caller's own error handling.
    """
    kwargs.setdefault("timeout", _INSTANCE_REQUEST_TIMEOUT)
    try:
        return method(url, **kwargs)
    except requests.exceptions.Timeout:
        _logger.warning("MicroStrategy extraction: instance-executing request timed out, retrying once: %s", url)
        return method(url, **kwargs)


def _post_instance(session, url, **kwargs):
    return _instance_request(session.post, url, **kwargs)


def _get_instance(session, url, **kwargs):
    return _instance_request(session.get, url, **kwargs)
