"""Select guest programs from one host-pinned kernel boot argument.

This untrusted guest selection grants no authority or network access.
"""
from pathlib import Path


KEY = 'agent_platform.mode'


def select_mode(command_line):
    values = [part for part in command_line.split()
              if part == KEY or part.startswith(KEY + '=')]
    if len(values) != 1 or values[0] not in (KEY + '=desktop', KEY + '=automated'):
        raise ValueError('A single valid host-selected guest boot mode is required.')
    return values[0].split('=', 1)[1]


if __name__ == '__main__':
    print(select_mode(Path('/proc/cmdline').read_text()))
