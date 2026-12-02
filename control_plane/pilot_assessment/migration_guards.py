"""Frozen empty-table guard for the migration graphs that hold the assessment tables.

This checks data only; Django migration operations own all schema changes.
"""


def require_empty(apps, schema_editor, *, app_label):
    # The scope is a migration graph that holds the four assessment models; any other app refuses.
    try:
        models = [apps.get_model(app_label, name) for name in (
            'PilotValueAssessment', 'PilotValueNoticeReceipt',
            'PilotValueParticipant', 'PilotValueMeasurementSource')]
    except LookupError:
        raise ValueError('Unknown assessment migration scope.') from None
    connection = schema_editor.connection
    if not connection.in_atomic_block:
        raise RuntimeError('The assessment removal requires an atomic migration.')
    with connection.cursor() as cursor:
        if connection.vendor == 'postgresql':
            cursor.execute("SET LOCAL lock_timeout='1s'")
            cursor.execute("SET LOCAL statement_timeout='30s'")
            tables = ','.join(connection.ops.quote_name(model._meta.db_table)
                              for model in sorted(models, key=lambda item: item._meta.db_table))
            cursor.execute('LOCK TABLE ' + tables + ' IN ACCESS EXCLUSIVE MODE')
        if any(model.objects.using(connection.alias).exists() for model in models):
            raise RuntimeError('The assessment storage is not empty; retain it and use a fresh database.')
