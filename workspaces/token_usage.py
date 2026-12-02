"""Metadata-only token reporting contract; no guest or client supplies an owner."""


def _projection():
    from .extensions import require_provided
    return require_provided('ledger_projection')


def review_usage_projection(config, review_model):
    """Return the registered ``usage_projection`` metadata for a reviewer configuration."""
    return _projection().projection(config, review_model)


def review_transport_options(config):
    """Return optional review model transport options for ``config``, or an empty dict."""
    if 'usage_projection' not in config:
        return {}
    return _projection().transport_options(config)


def review_observation_enabled(config):
    """Return whether ``config`` enables review call observation."""
    if 'usage_projection' not in config:
        return False
    return _projection().observation_enabled(config)


# Note: the former name, kept for one release because a released reviewer launcher imports it.
review_performance_enabled = review_observation_enabled


def review_usage_sink(config, binding, profile):
    """Return the reviewer's usage sink for ``config``, or None when none is configured."""
    if 'usage_projection' not in config:
        return None
    return _projection().sink(config, binding, profile)


def projected_provenance(value):
    """Return whether a registered projection accepts reviewer execution provenance ``value``."""
    from .extensions import NotOffered
    try:
        projection = _projection()
    except NotOffered:
        return False
    return projection.provenance_checked(value) is True


def projected_reviews_pending(db, store):
    """Return whether the registered projection holds a review of reviewer namespace ``store`` that it has not yet
    acknowledged, in the transaction ``db``. Only a projected provenance asks, and only a registered projection gives
    one. An open tree has none. A commercial tree refuses (``EditionRefused``) a projection without this answer or with
    an answer that is not a bool."""
    from .edition import open_tree
    if open_tree():
        return False
    pending = getattr(_projection(), 'reviews_pending', None)
    if not callable(pending):
        from .edition import EditionRefused
        raise EditionRefused('The review projection part is malformed.')
    answer = pending(db, store)
    if type(answer) is not bool:
        from .edition import EditionRefused
        raise EditionRefused('The review projection part is malformed.')
    return answer
