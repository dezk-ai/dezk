"""ADR 0209 phase 2: write the pinned assistant profile that the data plane holds.

The profile is the host-pinned instructions and the tool declarations of the
assistant bots. The data plane reads it from workspaces/assistant_profile.json
(the Admin assistant's open entry) and, in an edition with an extension, from more
files (the file of the tools, read kinds and roles that the admin tool kinds add,
which ``workspaces.assistant_tools`` names, and one file for each reserved kind that
an extension adds, named by the kind's entry). It never imports the control
plane. The open edition writes the first file only, and the first file is the same
in each edition.
tenancy/test_assistant_bots.py fails when a file differs from this value.
"""
import json
from pathlib import Path

from django.core.management.base import BaseCommand

from workspaces.assistant_contract import ADMIN, registered

PATH = Path(__file__).resolve().parents[3] / 'workspaces' / 'assistant_profile.json'


def texts():
    """{path: text} of each profile file of this edition."""
    from tenancy.assistant_bots import profile_parts
    from workspaces import assistant_tools
    entry, extension, added = profile_parts()
    # The data plane reads the admin tool kinds' file at this name (workspaces.assistant_tools.profile).
    extended = PATH.with_name(assistant_tools.EXTENSION_PROFILE_PATH.name)
    files = [(PATH, ADMIN, entry), (extended, ADMIN, extension),
             *((PATH.with_name(found['profile_file']), kind, added[kind]) for kind, found in registered().items())]
    return {path: json.dumps({kind: value}, indent=1, sort_keys=True, ensure_ascii=False) + '\n'
            for path, kind, value in files if value is not None}


class Command(BaseCommand):
    help = 'Write the pinned assistant profile files in workspaces/ from the control plane assistant code.'

    def handle(self, *args, **options):
        for path, text in texts().items():
            path.write_text(text, encoding='utf-8')
            self.stdout.write(str(path))
