"""Inspect local Git checkout state without fetching or updating it."""
from dataclasses import dataclass, field
import os
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from dotfiles_status import status_paths  # noqa: E402

REPO = Path(__file__).resolve().parents[1]


@dataclass
class GitState:
    path: Path
    branch: str | None
    upstream: str | None
    default_branch: str | None = None
    ahead: int = 0
    behind: int = 0
    changed: list = field(default_factory=list)  # paths with uncommitted changes


@dataclass
class Problem:
    summary: str
    fix: str
    blocking: bool = True  # worth stopping an apply for; a failed fetch isn't


def git(path, *args, timeout=None):
    # Never let git wait for a password: these checks must not hang.
    env = dict(os.environ, GIT_TERMINAL_PROMPT='0', GIT_OPTIONAL_LOCKS='0')
    return subprocess.run(['git', '-C', str(path), *args], text=True, capture_output=True,
                          env=env, timeout=timeout, check=False)


def changed_paths(path):
    """Paths with uncommitted changes, one per file (untracked folders listed file by file)."""
    return status_paths(git(path, 'status', '--porcelain', '-z', '--untracked-files=all').stdout)


def git_state(path):
    """Return the GitState of the checkout at `path`, or None if it isn't one."""
    try:
        if git(path, 'rev-parse', '--is-inside-work-tree').stdout.strip() != 'true':
            return None
    except FileNotFoundError:  # git isn't installed
        return None
    branch = git(path, 'symbolic-ref', '--quiet', '--short', 'HEAD').stdout.strip() or None
    upstream = git(path, 'rev-parse', '--abbrev-ref', '--symbolic-full-name', '@{upstream}')
    state = GitState(Path(path), branch, upstream.stdout.strip() if upstream.returncode == 0 else None)
    default = git(path, 'symbolic-ref', '--quiet', '--short', 'refs/remotes/origin/HEAD').stdout.strip()
    state.default_branch = default.removeprefix('origin/') or None
    state.changed = changed_paths(path)
    if state.upstream:
        counts = git(path, 'rev-list', '--left-right', '--count', 'HEAD...@{upstream}')
        if counts.returncode == 0:
            state.ahead, state.behind = (int(n) for n in counts.stdout.split())
    return state


def tilde(path):
    home = Path(os.environ.get('HOME', '/'))
    path = Path(path)
    return f'~/{path.relative_to(home)}' if path.is_relative_to(home) else str(path)


def bullets(paths, indent=6, limit=10):
    """File paths one per line, for lists too long to read on one line. limit=None shows all
    of them: use that for anything someone is asked to approve."""
    pad = ' ' * indent
    lines = [f'\n{pad}- {path}' for path in (paths if limit is None else paths[:limit])]
    if limit is not None and len(paths) > limit:
        lines.append(f'\n{pad}  ...and {len(paths) - limit} more')
    return ''.join(lines)


def listing(paths, limit=5):
    shown = ', '.join(paths[:limit])
    return shown + (f' and {len(paths) - limit} more' if len(paths) > limit else '')


def plural(count, word):
    return f'{count} {word}{"" if count == 1 else "s"}'


def repo_problems(state):
    """What's out of step in a checkout of this repo, with the command that fixes each."""
    where = f'git -C {tilde(state.path)}'
    problems = []
    if state.branch is None:
        problems.append(Problem('not on a branch', f'{where} switch {state.default_branch or "main"}'))
    elif state.default_branch and state.branch != state.default_branch:
        problems.append(Problem(f'on branch {state.branch}, not {state.default_branch}',
                                f'{where} switch {state.default_branch} (if you are done testing that branch)'))
    problems.extend(_sync_problems(state, pull=f'{where} pull --rebase --autostash',
                                   push=f'{where} push', status=f'{where} status'))
    return problems


def dotfiles_problems(state):
    """What's out of step in the Chezmoi source, with the command that fixes each."""
    return _sync_problems(state, pull='chezmoi update', push='chezmoi git -- push',
                          status='chezmoi git -- status',
                          commit_fix='review the changed source files with chezmoi git -- status')


def _sync_problems(state, pull, push, status, commit_fix=None):
    problems = []
    if not state.upstream:
        problems.append(Problem("No upstream is configured for this branch", status, blocking=False))
    if state.behind:
        problems.append(Problem(f'{plural(state.behind, "commit")} behind the last fetched upstream', pull))
    if state.ahead:
        problems.append(Problem(f'{plural(state.ahead, "commit")} ahead of the last fetched upstream', push,
                                blocking=False))
    if state.changed:
        problems.append(Problem(f'{plural(len(state.changed), "uncommitted change")}:{bullets(state.changed)}',
                                commit_fix or f'review with {status}, then commit or discard them'))
    return problems


def dotfiles_source():
    try:
        result = subprocess.run(['chezmoi', 'source-path'], text=True, capture_output=True, check=False)
    except FileNotFoundError:
        return None
    source = Path(result.stdout.strip())
    return source if result.returncode == 0 and (source / '.git').exists() else None
