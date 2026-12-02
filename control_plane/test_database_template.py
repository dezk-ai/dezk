"""One migrated PostgreSQL test template for CI shard workers; no
production database use."""


def postgresql_template(name, drop=False):
    """Migrate one PostgreSQL test database for shard workers to copy, or drop it.
    Django's own test setup builds it, so a copy equals a migrated worker database."""
    import django
    django.setup()
    from django.db import connections
    if set(connections) != {'default'} or connections['default'].vendor != 'postgresql':
        raise ValueError('PostgreSQL test templates require one PostgreSQL database.')
    connection = connections['default']
    if drop:
        connection.creation._destroy_test_db(name, verbosity=0)
        return
    connection.settings_dict['TEST']['NAME'] = name
    connection.settings_dict['TEST']['TEMPLATE'] = None
    connection.creation.create_test_db(verbosity=0, autoclobber=True, serialize=False)
    # A template must have no open session when a worker copies it.
    connection.close()


if __name__ == '__main__':
    import os
    import sys
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'control_plane.settings')
    if sys.argv[1:2] == ['--postgresql']:
        postgresql_template(sys.argv[2])
    elif sys.argv[1:2] == ['--drop-postgresql']:
        postgresql_template(sys.argv[2], drop=True)
    else:
        raise SystemExit('Usage: --postgresql NAME | --drop-postgresql NAME')
