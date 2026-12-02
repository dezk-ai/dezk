"""Closed skill operations on model-defined current content records."""
from .content_operation_records import PostgreSQLContentOperationRecords
from .skill_records import SkillConflict, SkillOperation


class PostgreSQLSkillRecords(PostgreSQLContentOperationRecords):
    operation_type = SkillOperation
    conflict = SkillConflict
    conflict_message = 'Skill record conflicts with an existing record.'
