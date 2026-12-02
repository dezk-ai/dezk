"""Fixed schema catalog queries for trusted service policy constants."""

_QUERIES = {'constraints': 'SELECT '
                'c.relname,k.contype,pg_get_constraintdef(k.oid),k.convalidated,k.condeferrable,k.condeferred '
                'FROM pg_constraint k JOIN pg_class c ON c.oid=k.conrelid JOIN '
                'pg_namespace n ON n.oid=c.relnamespace WHERE '
                "n.nspname='model_ledger' ORDER BY 1,2,3",
 'defaults': 'SELECT c.relname,a.attname,pg_get_expr(d.adbin,d.adrelid) FROM '
             'pg_attrdef d JOIN pg_class c ON c.oid=d.adrelid JOIN '
             'pg_namespace n ON n.oid=c.relnamespace JOIN pg_attribute a ON '
             'a.attrelid=c.oid AND a.attnum=d.adnum WHERE '
             "n.nspname='model_ledger' ORDER BY 1,2",
 'functions': 'SELECT p.proname,pg_get_functiondef(p.oid) FROM pg_proc p JOIN '
              'pg_namespace n ON n.oid=p.pronamespace WHERE '
              "n.nspname='model_ledger' ORDER BY 1,2",
 'indexes': 'SELECT '
            'c.relname,pg_get_indexdef(i.indexrelid),i.indisvalid,i.indisready '
            'FROM pg_index i JOIN pg_class c ON c.oid=i.indrelid JOIN '
            'pg_namespace n ON n.oid=c.relnamespace WHERE '
            "n.nspname='model_ledger' ORDER BY 1,2",
 'triggers': 'SELECT c.relname,pg_get_triggerdef(t.oid),t.tgenabled FROM '
             'pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid JOIN '
             'pg_namespace n ON n.oid=c.relnamespace WHERE '
             "n.nspname='model_ledger' AND NOT t.tgisinternal ORDER BY 1,2"}


def catalog_queries(schema):
    """Bind the fixed namespace selected by trusted host code, never a caller."""
    return {key: query.replace("'model_ledger'", repr(schema)) for key, query in _QUERIES.items()}
