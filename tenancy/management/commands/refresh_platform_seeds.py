"""Publish the new and changed platform seeds of the serving release on an install.

The build scanned each seed once (scripts/seed_scan.py). This command publishes a seed only when
the digest of its files equals the scanned digest and the verdict is `safe`, through the ADR 0124
candidate and publish functions, which give each step to the operator history writer (an open tree keeps no
history row).
It deletes nothing. It does not retire the earlier revision, so a selection that pins it stays valid.
A skill with no seed stays on an install. A name whose newest revision is retired (an extension retires one)
stays retired. A selection that pins a retired revision stays valid.
With --release-skills it handles only the skills that each install holds with no click.
The result is one JSON line on stdout. This is an application guard.
"""
import json
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand

SEEDS = Path(settings.BASE_DIR) / 'scripts' / 'platform_skill_seeds'
SCAN = Path(settings.BASE_DIR) / 'seed-scan.json'
# Seeds intentionally restored after a specific prior retirement, mapped to the retired
# digest(s) being undone. Retiring any newer revision stays retired even on later releases.
RESTORED_SEEDS = {
    'meeting-recap': frozenset({'c7ca64ef043e5419fa2ecb876bcb8a68ddc146e7f0cacdc11e1e1a3db52d80cf'}),
}


def seed_bundles(root=SEEDS):
    """The seeds of this release: each folder under ``root`` with a SKILL.md, with its name, description and files."""
    from tenancy.views import _skill_description
    from workspaces.skill_store import seed_files
    bundles = []
    for folder in sorted(path for path in root.iterdir() if (path / 'SKILL.md').is_file()):
        files = seed_files(folder)
        bundles.append({'name': folder.name, 'description': _skill_description(files['SKILL.md']), 'files': files})
    return bundles


def scanned():
    """The seeds of the release's scan file; a release with no file has no scanned seed."""
    try:
        document = json.loads(SCAN.read_text())
    except (OSError, ValueError):
        return {}
    seeds = document.get('seeds') if type(document) is dict and document.get('schema') == 1 else None
    return seeds if type(seeds) is dict else {}


def refresh(operator, reason, names=None, republish=RESTORED_SEEDS):
    from tenancy import platform_skills as library
    from tenancy.models import PlatformSkill
    from tenancy.operator_actions import ConsoleDenied
    from workspaces.skill_store import bundle_digest
    scans, published, left_out, kept = scanned(), [], [], 0
    for bundle in seed_bundles():
        if names is not None and bundle['name'] not in names:
            continue
        name, digest = bundle['name'], bundle_digest(bundle['files'])
        rows = PlatformSkill.objects.filter(name=name)
        newest = rows.order_by('-revision').first()
        if rows.filter(digest=digest, state=PlatformSkill.State.PUBLISHED).exists():
            kept += 1
            continue
        if newest is not None and newest.state == PlatformSkill.State.RETIRED:
            if newest.digest not in republish.get(name, ()) or rows.filter(digest=digest).exists():
                left_out.append({'name': name, 'why': 'retired'})
                continue
        if (entry := scans.get(name)) is None or entry.get('digest') != digest:
            left_out.append({'name': name, 'why': 'no-scan'})
        elif entry.get('verdict') != 'safe':
            left_out.append({'name': name, 'why': 'scan-refused'})
        else:
            try:
                row = library.create_candidate(operator=operator, reason=reason, bundle={
                    **bundle, 'identifier': 'platform:' + name, 'source': 'platform',
                    'trust_level': 'platform', 'scan_verdict': 'safe'})
                library.publish(operator=operator, reason=reason, skill_id=row.pk)
            except (ValidationError, ConsoleDenied):
                left_out.append({'name': name, 'why': 'refused'})
            else:
                published.append(name)
    return {'published': published, 'kept': kept, 'left_out': left_out}


class Command(BaseCommand):
    help = 'Publish the new and changed seeds of this release that passed the build scan.'

    def add_arguments(self, parser):
        parser.add_argument('--operator', required=True, help="The operator's own active staff username.")
        parser.add_argument('--reason', required=True)
        # ADR 0247 amendment of 2026-11-10 (owner): an install holds every seed of its release, so this
        # flag names no subset any more. It stays because each release's install scripts pass it.
        parser.add_argument('--release-skills', action='store_true', help='The skills each install holds with no click: every seed.')

    def handle(self, *args, operator, reason, release_skills, **options):
        self.stdout.write(json.dumps(refresh(operator, reason, None), sort_keys=True))
