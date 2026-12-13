"""Model-owned native relations for composite service keys."""
from django.core.exceptions import ValidationError
from django.db import DEFAULT_DB_ALIAS, models


class CompositeForeignKey(models.BaseConstraint):
    def __init__(self, *, fields, to, to_fields, **kwargs):
        self.fields, self.to, self.to_fields = tuple(fields), to, tuple(to_fields)
        if not self.fields or len(self.fields) != len(self.to_fields):
            raise ValueError('A composite relation requires matching nonempty field lists.')
        super().__init__(**kwargs)

    def deconstruct(self):
        path, args, kwargs = super().deconstruct()
        return path, args, kwargs | dict(fields=self.fields, to=self.to, to_fields=self.to_fields)

    def __eq__(self, other):
        return isinstance(other, type(self)) and self.deconstruct() == other.deconstruct()

    def constraint_sql(self, model, schema_editor):
        parent = model._meta.apps.get_model(self.to)
        quote = schema_editor.quote_name
        columns = lambda owner, fields: ', '.join(quote(owner._meta.get_field(field).column) for field in fields)
        return ('CONSTRAINT ' + quote(self.name) + ' FOREIGN KEY (' + columns(model, self.fields)
            + ') REFERENCES ' + quote(parent._meta.db_table) + ' (' + columns(parent, self.to_fields)
            + ') DEFERRABLE INITIALLY DEFERRED')

    def create_sql(self, model, schema_editor):
        return ('ALTER TABLE ' + schema_editor.quote_name(model._meta.db_table)
            + ' ADD ' + self.constraint_sql(model, schema_editor))

    def remove_sql(self, model, schema_editor):
        return ('ALTER TABLE ' + schema_editor.quote_name(model._meta.db_table)
            + ' DROP CONSTRAINT ' + schema_editor.quote_name(self.name))

    def validate(self, model, instance, exclude=None, using=DEFAULT_DB_ALIAS):
        if exclude and set(exclude) & set(self.fields):
            return
        values = [getattr(instance, model._meta.get_field(field).attname) for field in self.fields]
        if any(value is None for value in values):
            return
        parent = model._meta.apps.get_model(self.to)
        if not parent._default_manager.using(using).filter(**dict(zip(self.to_fields, values, strict=True))).exists():
            raise ValidationError(self.get_violation_error_message(), code=self.violation_error_code)

    def _check(self, model, connection):
        parent = model._meta.apps.get_model(self.to)
        return (self._check_references(model, [(field,) for field in self.fields])
            + self._check_references(parent, [(field,) for field in self.to_fields]))
