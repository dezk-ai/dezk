"""Operator-only topology metadata; no credentials, SQL, DDL or authorization."""
from dataclasses import dataclass
from typing import Literal, Protocol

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


class TopologySelector(Protocol):
    def bind(self, member: str) -> MemberBinding:
        """Bind one closed member to its current canonical model authority."""
        ...

    def select(self, members: frozenset[str]) -> TopologyLayout:
        """Return the exact closed layout, or raise ValueError without effects."""
        ...
