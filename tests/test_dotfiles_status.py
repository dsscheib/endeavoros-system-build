"""Exercise scoped staging against a real, isolated source repository."""
from contextlib import redirect_stdout
import io
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import chezmoi_conflicts
from dotfiles_status import mise_changes, print_review


class DotfilesStatusTests(unittest.TestCase):
    def test_reviewed_commit_keeps_unrelated_staging_and_finishes_a_staged_rename(self):
        with tempfile.TemporaryDirectory() as scratch:
            source = Path(scratch)

            def git(*args):
                return subprocess.check_output(['git', '-C', scratch, *args], text=True)

            git('init', '-q')
            git('config', 'user.email', 'synthetic@example.invalid')
            git('config', 'user.name', 'Synthetic fixture')
            locks = source / 'locks'
            locks.mkdir()
            (locks / 'old').write_text('old lock')
            (source / 'unrelated').write_text('before')
            git('add', '.')
            git('commit', '-qm', 'fixture')
            git('mv', 'locks/old', 'locks/new [literal]')
            (source / 'unrelated').write_text('after')
            git('add', 'unrelated')
            with patch('dotfiles_status.source_path', return_value=locks):
                paths = mise_changes(source, ['/fixture/locks'])
            self.assertEqual(paths, ['locks/new [literal]', 'locks/old'])
            with redirect_stdout(io.StringIO()) as output:
                print_review(source, paths)
            for line in output.getvalue().splitlines():
                argv = shlex.split(line)
                if argv[:3] == ['chezmoi', 'git', '--'] and argv[3] in ('add', 'rm', 'commit'):
                    git(*argv[3:])
            self.assertEqual(git('show', 'HEAD:unrelated'), 'before')
            self.assertEqual(git('show', 'HEAD:locks/new [literal]'), 'old lock')
            self.assertNotIn('locks/old', git('ls-tree', '-r', '--name-only', 'HEAD'))
            self.assertEqual(git('diff', '--cached', '--name-only'), 'unrelated\n')

    def test_conflicts_skip_modify_scripts_and_quote_paths(self):
        paths = chezmoi_conflicts.conflicts(" M upstream\nM  local\nMM config's value\nMM generated")
        stuck = chezmoi_conflicts.prompting(paths, lambda name: 'modify_generated' if name == 'generated' else '')
        self.assertEqual(stuck, ["config's value"])
        self.assertIn('chezmoi diff -- "$HOME"/', chezmoi_conflicts.resolution(stuck[0]))

    def test_status_like_filename_suffix_never_produces_mutating_commands(self):
        paths = chezmoi_conflicts.conflicts('MM file with a newline\nMM .bashrc')
        report = '\n'.join(map(chezmoi_conflicts.resolution, paths))
        self.assertNotIn('--force', report)
        self.assertNotIn('chezmoi re-add', report)
