"""Availability checks over native bundles, before any quarantine or install.

This uses Hermes's own concrete support references.
It does not fetch content, infer dependencies, or verify runtime compatibility.
"""


def bundle_available(bundle, *, files=None):
    from tools.skills_hub_models import _referenced_support_paths

    files = bundle.files if files is None else files
    text = files.get('SKILL.md')
    if isinstance(text, bytes):
        try:
            text = text.decode('utf-8')
        except UnicodeDecodeError:
            return False
    if not isinstance(text, str):
        return False
    # The pinned GitHub source clears this marker when a tree or blob fetch
    # fails. It can still return a bundle that must not become usable here.
    metadata = getattr(bundle, 'metadata', {})
    if type(metadata) is not dict:
        return False
    revision = metadata.get('source_revision')
    if (('source_revision' in metadata or bundle.source == 'github')
            and (type(revision) is not str or not revision)):
        return False
    required = _referenced_support_paths(text)
    return required is not None and required <= files.keys()
