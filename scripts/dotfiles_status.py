#!/usr/bin/env python3
"""List and review only the Chezmoi source paths changed by a Mise bump."""
from pathlib import Path
import shlex
import subprocess
import sys


def status_paths(porcelain_z):
    """Paths in `git status --porcelain -z` output, one per file, both sides of a rename."""
    entries, paths, index = porcelain_z.split('\0'), [], 0
    while index < len(entries):
        entry = entries[index]
        index += 1
        if len(entry) >= 4:
            paths.append(entry[3:])
            if entry[0] in 'RC':
                # A staged rename or copy is followed by its old path; a rename's is a deletion.
                if entry[0] == 'R' and index < len(entries):
                    paths.append(entries[index])
                index += 1
    return paths


def changed_source_paths(source):
    """Paths with uncommitted changes in the Chezmoi source, one per file."""
    return status_paths(subprocess.run(
        ['git', '--no-optional-locks', '-C', str(source), 'status', '--porcelain', '-z', '--untracked-files=all'],
        text=True, capture_output=True, check=True).stdout)


def source_path(*args):
    result = subprocess.run(['chezmoi', 'source-path', *args], text=True, capture_output=True, check=True)
    return Path(result.stdout.rstrip('\n'))


def mise_changes(source, targets):
    roots = [source_path(str(target)).relative_to(source) for target in targets]
    return sorted({p for p in changed_source_paths(source)
                   if any(Path(p).is_relative_to(root) for root in roots)})


def print_review(source, paths):
    if not paths:
        return
    print("Review these changed Mise paths, including any edits that predate the bump:")
    for path in paths:
        print(f"  {path!r}")
    def pathspecs(names):
        return " ".join(shlex.quote(f":(literal){p}") for p in names)

    specs = pathspecs(paths)
    present = [path for path in paths if (source / path).exists() or (source / path).is_symlink()]
    missing = [path for path in paths if path not in present]
    print(f"chezmoi git -- diff HEAD -- {specs}")
    print("For new files, inspect their contents as well (Git diff does not show untracked files).")
    if present:
        print(f"chezmoi git -- add -- {pathspecs(present)}")
    if missing:
        print(f"chezmoi git -- rm --cached --ignore-unmatch -- {pathspecs(missing)}")
    print("Run the scoped diff again immediately before committing. Git takes the current contents of these paths.")
    print(f"chezmoi git -- commit -m 'Bump Mise tools' -- {specs}")
    print("Review every pending commit with 'chezmoi git -- log @{u}..' before pushing.")


if __name__ == '__main__':
    try:
        source = source_path()
        print_review(source, mise_changes(source, sys.argv[1:]))
    except (subprocess.CalledProcessError, OSError, ValueError):
        sys.exit("Couldn't list the changed Mise source paths. Review with: chezmoi git -- status")
