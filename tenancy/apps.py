from django.apps import AppConfig


class TenancyConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'tenancy'

    def ready(self):
        from .password_recovery_logging import install
        install()
        from django.db.backends.signals import connection_created
        from control_plane.database_profile import configured_connection
        connection_created.connect(configured_connection, dispatch_uid='control-plane.database-identity')
        from . import sign_in  # noqa: F401  (registers the ADR 0098 login stamp)
        sign_in.install_login_metadata()
        # docs/editions.md: in a tree with extensions, the extension gives the save, clean and delete rules
        # of the models of the shared schema that only it writes. The tree decides, not the edition setting of the
        # process, and a tree without the part does not start.
        from workspaces.edition import COMMERCIAL, open_tree
        if not open_tree():
            from workspaces.extensions import provided
            provided('saved_row_rules', {'DEZK_EDITION': COMMERCIAL}).install()
            # The sign-in activity part of tenancy.activity: a tree without it does not start, so a sign-in never
            # finds it missing after the session exists.
            provided('login_events', {'DEZK_EDITION': COMMERCIAL})
            # The marks of each sign-in (tenancy.sign_in): a tree without them does not start.
            sign_in.extension_marks()
            # The sign-in methods of the extension (tenancy.sign_in): a tree without them does not start, so a
            # request never finds them missing.
            sign_in.extension_methods()
            # The inputs of the node publication (publication.node_authority.extension_inputs): a tree without them does
            # not start, so a publication never finds them missing.
            from publication.node_authority import extension_inputs
            extension_inputs()
            # Audit 17 (P2H-1): each guard hook of the core (workspaces.extensions.GUARDS): a tree without one
            # does not start, so no guard finds its hook missing after an effect.
            from workspaces.extensions import check_guards
            check_guards()
        # An extension may connect its saved-row hooks.
        from . import audit_sink
        audit_sink.connect()
        # Count control-plane queries per caller before PostgreSQL.
        from control_plane import query_volume
        query_volume.install()
        # A request that ran no statement may answer a database failure with 503.
        from control_plane import availability
        availability.install()

        # Every enabled process lets an extension verify its authority access under its real identity.
        from .authority_write_hooks import starting
        starting()
