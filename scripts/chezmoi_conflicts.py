#!/usr/bin/env python3
"""Name externally edited targets that would stop an unattended Chezmoi apply."""
import os
from pathlib import Path
import shlex
import subprocess
import sys


def conflicts(status_text):
    """Return target paths whose `chezmoi status` line shows a change on both sides."""
    paths = []
    for line in status_text.splitlines():
        if len(line) < 4 or line[2] != ' ':
            continue
        if line[0] != ' ' and line[1] != ' ':
            paths.append(line[3:])
    return paths


def source_name(path):
    """The source file name chezmoi builds ~/`path` from, or '' if it can't tell."""
    result = subprocess.run(['chezmoi', 'source-path', str(Path(os.environ['HOME']) / path)],
                            text=True, capture_output=True, check=False)
    return Path(result.stdout.strip()).name if result.returncode == 0 else ''


def prompting(paths, lookup=None):
    """Drop targets that a modify_ script builds; chezmoi never prompts for those."""
    lookup = lookup or source_name
    return [path for path in paths if not lookup(path).startswith('modify_')]


def resolution(path):
    target = '"$HOME"/' + shlex.quote(path)
    return (f"{path!r}\n  Inspect: chezmoi diff -- {target}"
            f"\n  Keep the local edit: chezmoi re-add -- {target}"
            f"\n  Discard the local edit: chezmoi apply --force -- {target}")


if __name__ == '__main__':
    for path in prompting(conflicts(sys.stdin.read())):
        print(resolution(path))
