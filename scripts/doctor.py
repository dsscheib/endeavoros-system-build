#!/usr/bin/env python3
"""Report workstation drift without changing packages, dotfiles, or Git refs."""
import json
import os
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_pins  # noqa: E402
import chezmoi_conflicts  # noqa: E402
from sync_status import Problem, bullets, dotfiles_problems, git_state, listing, plural, repo_problems, tilde  # noqa: E402
import sync_status  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
TIMEOUT = 120


class NotChecked(Exception):
    """A check that couldn't run: reported as "not checked", never as fine."""


def run(*args, cwd=None):
    """Run a command; return (exit code, stdout), or (None, '') if it isn't installed."""
    try:
        result = subprocess.run(args, cwd=cwd, text=True, capture_output=True, stdin=subprocess.DEVNULL,
                                timeout=TIMEOUT, check=False)
    except FileNotFoundError:
        return None, ''
    except subprocess.TimeoutExpired:
        raise NotChecked(f'{args[0]} gave no answer within {TIMEOUT} seconds') from None
    return result.returncode, result.stdout


def check_repo():
    state = git_state(REPO)
    if state is None:
        return [Problem(f"{tilde(REPO)} isn't a git clone, so it can't be compared with its upstream",
                        'clone it again with git clone', blocking=False)]
    return repo_problems(state)


def check_dotfiles():
    if run('chezmoi', '--version')[0] is None:
        return [Problem("Chezmoi isn't installed", 'mise run apply')]
    source = sync_status.dotfiles_source()
    if source is None:
        return [Problem('Your dotfiles are not set up on this computer', 'mise run auth -- --step chezmoi')]
    state = git_state(source)
    if state is None:
        raise NotChecked('the Chezmoi source is not a readable Git worktree')
    return dotfiles_problems(state)


def check_chezmoi_apply():
    if sync_status.dotfiles_source() is None:
        raise NotChecked('your dotfiles are not set up here')
    code, status = run('chezmoi', 'status', cwd=os.environ.get('HOME'))
    if code != 0:
        return [Problem("Couldn't check whether your dotfiles are applied (chezmoi status failed)",
                        'chezmoi status, and fix the error it shows')]
    stuck = chezmoi_conflicts.prompting(chezmoi_conflicts.conflicts(status))
    problems = [Problem(f'{path!r} was edited outside Chezmoi and would stop apply',
                        chezmoi_conflicts.resolution(path))
                for path in stuck]
    # Second column set, first clear: the dotfiles changed and this computer didn't. Scripts (R) always show.
    waiting = [line[3:] for line in status.splitlines()
               if len(line) > 3 and line[0] == ' ' and line[1] not in ' R']
    if waiting:
        problems.append(Problem(f'{plural(len(waiting), "dotfile change")} not applied yet:'
                                f'{bullets(["~/" + p for p in waiting])}', 'chezmoi apply', blocking=False))
    return problems


def check_kernel_restart(modules=Path('/usr/lib/modules'), release=None):
    """A package upgrade can remove the modules tree for the running Arch kernel."""
    if not modules.is_dir():
        raise NotChecked('kernel modules directory is unavailable')
    running = release or os.uname().release
    if (modules / running).is_dir():
        return []
    if not any((entry / 'pkgbase').is_file() for entry in modules.iterdir()):
        raise NotChecked('no Arch kernel package was found in the modules directory')
    return [Problem(f'The running kernel {running} no longer has an installed modules directory',
                    'reboot into the installed kernel')]


def check_firmware():
    code, out = run('fwupdmgr', 'get-updates', '--json', '--no-unreported-check', '--no-metadata-check')
    if code is None:
        raise NotChecked('fwupdmgr is not installed')
    try:
        data = json.loads(out)
        devices = [d.get('Name', '?') for d in data['Devices'] if d.get('Releases')]
    except (ValueError, AttributeError, KeyError, TypeError):
        # Includes an error answer ({"Error": ...}), which isn't "no updates".
        raise NotChecked("fwupdmgr's answer couldn't be read") from None
    if not devices:
        return []
    return [Problem(f'Firmware updates for {listing(devices)}',
                    'fwupdmgr update (it may restart the computer)', blocking=False)]


def check_mise_tools():
    code, out = run('mise', 'outdated', '--bump', '--json', cwd=os.environ.get('HOME'))
    if code is None:
        raise NotChecked('mise is not installed')
    if code != 0:
        return [Problem("Couldn't check your dev tools for newer versions", 'mise run update -- --only mise', blocking=False)]
    try:
        tools = sorted(json.loads(out or '{}'))
    except ValueError:
        raise NotChecked("mise's answer couldn't be read") from None
    if not tools:
        return []
    return [Problem(f'{plural(len(tools), "dev tool")} {"has" if len(tools) == 1 else "have"} newer versions: '
                    f'{listing(tools)}',
                    'mise run update -- --only mise --bump-mise (once a month is plenty; see docs/updating.md)',
                    blocking=False)]


def check_repo_pins():
    behind, failed = [], []
    for pin, _, _, status in check_pins.check(REPO, check_pins.PINS):
        if status.startswith('update available'):
            behind.append(pin.name)
        elif status.startswith('check failed'):
            failed.append(pin.name)
    problems = []
    if behind:
        problems.append(Problem(f'{plural(len(behind), "pin")} {"has" if len(behind) == 1 else "have"} '
                                f'newer versions: {listing(behind)}', 'mise run pins, then see "Monthly: newer pinned '
                                'downloads" in docs/updating.md', blocking=False))
    if failed:
        problems.append(Problem(f"Couldn't check {listing(failed)} for newer versions", 'mise run pins',
                                blocking=False))
    return problems


# (label for problems, what "fine" looks like, check)
CHECKS = (
    ('This repo', 'This repo is in sync with its last fetched upstream', check_repo),
    ('Dotfiles', 'Your dotfiles are in sync with their last fetched upstream', check_dotfiles),
    ('Dotfiles', 'Your dotfiles are applied', check_chezmoi_apply),
    ('Kernel', 'The running kernel still has its modules directory', check_kernel_restart),
    ('Firmware', 'No firmware updates', check_firmware),
    ('Dev tools', 'Dev tools are current', check_mise_tools),
    ('This repo', "This repo's pinned downloads are current", check_repo_pins),
)


def main(argv=None):
    if argv if argv is not None else sys.argv[1:]:
        raise SystemExit('Usage: mise run doctor   (it takes no options)')
    print('Checking this computer. This takes a few seconds. Git status uses the last fetched upstream.\n')
    needs_you = suggestions = unchecked = 0
    for label, ok_text, check in CHECKS:
        try:
            problems = check()
        except NotChecked as reason:
            unchecked += 1
            print(f'  --  {label}: not checked ({reason})')
            continue
        except Exception as error:  # One broken check shouldn't hide the others.
            problems = [Problem(f'This check failed: {error}', 'report it', blocking=False)]
        if not problems:
            print(f'  ok  {ok_text}')
            continue
        for problem in problems:
            mark = 'FIX' if problem.blocking else 'tip'
            needs_you += problem.blocking
            suggestions += not problem.blocking
            print(f'  {mark} {label}: {problem.summary}')
            print(f'      -> {problem.fix}')
    print()
    if needs_you:
        print(f'{plural(needs_you, "thing")} to fix (FIX), {plural(suggestions, "suggestion")} (tip). '
              'Run the commands after the arrows.')
        return 1
    not_checked = f' {plural(unchecked, "check")} couldn\'t run (--).' if unchecked else ''
    if suggestions:
        print(f'Nothing to fix. {plural(suggestions, "suggestion")} (tip) above, when you have time.{not_checked}')
    elif unchecked:
        print(f'Nothing to fix in what was checked.{not_checked}')
    else:
        print('Everything is in order.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
