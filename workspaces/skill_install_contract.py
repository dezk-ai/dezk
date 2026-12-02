"""Closed host content seam for an ordinary public-skill installation request."""
import json
import re

from .firecracker import ProviderDenied


_IDENTIFIER = re.compile(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+\Z")


def install_identifier_checked(identifier):
    """The fixed guest install surface accepts full path identifiers only."""
    if (type(identifier) is not str or len(identifier.encode('utf-8')) > 256
            or _IDENTIFIER.fullmatch(identifier) is None
            or any(part in ('.', '..') for part in identifier.split('/'))):
        raise ProviderDenied('Use a full skill identifier supported by this computer.')
    return identifier


def install_request_text(identifier):
    identifier = install_identifier_checked(identifier)
    return ('Install exactly this public Hermes skill into my computer: ' + json.dumps(identifier) + '. '
            'Use the existing skill_install tool with that exact identifier, finding the tool with '
            'tool_search if it is not listed directly. Do not install a different skill, replace an '
            'existing skill, bypass scanning, or change company settings. After the tool answers, '
            'check skills_list and report its actual result. Installation alone does not prove that '
            'the skill works here. Do not claim success when installation was refused or unconfirmed.')
