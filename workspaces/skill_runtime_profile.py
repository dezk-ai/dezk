"""The verified skill runtime profile name pattern.

This leaf module imports only ``re``, so the launcher composition (ADR 0211)
and the skill catalog share one definition without a heavy import graph.
"""
import re


PROFILE = re.compile(r'[a-z0-9][a-z0-9_.:-]{0,99}\Z')
