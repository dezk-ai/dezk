"""The common data class for launcher storage selections in both script import layouts."""
from dataclasses import dataclass, fields
from pathlib import Path


@dataclass(frozen=True)
class StorageSelection:
    """The existing launcher's requested or checked storage selections."""

    control_plane_db: str | None = None
    control_plane_database_profile: Path | None = None
    alert_database_profile: Path | None = None
    observation_database_profile: Path | None = None

    def __post_init__(self):
        from scripts.runtime_storage import storage_modes
        if self.control_plane_db is not None and (
                type(self.control_plane_db) is not str or self.control_plane_db not in storage_modes()):
            raise ValueError('Unknown control-plane storage selection.')
        if any(value is not None and not isinstance(value, Path)
               for value in (getattr(self, item.name) for item in fields(self) if item.name != 'control_plane_db')):
            raise ValueError('Storage profile paths must be Path values or None.')
