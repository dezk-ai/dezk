"""The newest revision per name of an immutable-revision table, chosen in SQL.

Connectors, company skills, company plugins and model endpoints keep every
revision; reading them all to keep the newest per name made each listing
grow with the edit history.
"""
from django.db.models import OuterRef, Subquery


def newest(revisions, field):
    """The newest revision for each ``field`` value of ``revisions``, a
    related manager or queryset already scoped to one organization."""
    latest = revisions.filter(**{field: OuterRef(field)}).order_by('-revision').values('pk')[:1]
    return revisions.filter(pk=Subquery(latest))
