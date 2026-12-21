"""Operator-only topology metadata; no credentials, SQL, DDL or authorization."""
from dataclasses import dataclass
from typing import Literal

from .registry import ServiceSchema


@dataclass(frozen=True)
class SchemaInstanceBinding:
    source: ServiceSchema
    target_schema: str

    @property
    def requires_instance_generation(self) -> bool:
        return self.target_schema != self.source.schema


@dataclass(frozen=True)
class MemberBinding:
    member: str
    group: Literal['stack']
    schema_instance: SchemaInstanceBinding | None


@dataclass(frozen=True)
class DatabaseGroup:
    name: Literal['stack']
    members: tuple[str, ...]


@dataclass(frozen=True)
class TopologyLayout:
    schema: Literal[1]
    groups: tuple[DatabaseGroup, ...]
    bindings: tuple[MemberBinding, ...]
