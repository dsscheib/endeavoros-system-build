"""Run the Antigravity CLI install tasks with real Ansible in a scratch home folder.

agy updates itself in place, so `apply` must never install the pinned version
over a newer self-updated one.
"""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[1]
TASKS = REPO / 'ansible/roles/ai_agents/tasks/antigravity.yml'
PLAYBOOK = '''- hosts: localhost
  connection: local
  gather_facts: false
  vars:
    workstation_home: "{home}"
    workstation_local_bin: "{home}/.local/bin"
    repo_root: "{repo}"
    pinned_downloads:
      antigravity_cli:
        version: "{pin}"
        # Unreachable: a test that installs the pin fails at the download.
        url: http://127.0.0.1:9/cli_linux_x64.tar.gz
        sha256: "{sha}"
  tasks:
    - name: Run the Antigravity tasks
      ansible.builtin.include_tasks: "{tasks}"
'''


@unittest.skipUnless(shutil.which('ansible-playbook'), 'ansible-playbook is not installed')
class AntigravityInstallTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='eos-agy-test-')
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name) / 'home'
        (self.home / '.local/bin').mkdir(parents=True)
        self.base = self.home / '.local/share/eos-workstation'
        self.versions = self.base / '.antigravity-cli.versions'
        self.link = self.base / 'antigravity-cli'

    def install(self, folder, reports):
        """Put an agy binary that reports version `reports` in versions/`folder`."""
        binary = self.versions / folder / 'antigravity'
        binary.parent.mkdir(parents=True)
        binary.write_text(f'#!/bin/sh\necho {reports}\n')
        binary.chmod(0o755)

    def activate(self, folder):
        self.link.symlink_to(self.versions / folder)

    def apply(self, pin):
        playbook = self.home.parent / 'playbook.yml'
        playbook.write_text(PLAYBOOK.format(home=self.home, repo=REPO, pin=pin, sha='0' * 64, tasks=TASKS))
        env = dict(os.environ, HOME=str(self.home), ANSIBLE_ROLES_PATH=str(REPO / 'ansible/roles'),
                   ANSIBLE_LOCALHOST_WARNING='false', ANSIBLE_INVENTORY_UNPARSED_WARNING='false',
                   ANSIBLE_NOCOLOR='1')
        return subprocess.run(['ansible-playbook', str(playbook)], env=env, capture_output=True,
                              text=True, timeout=300)

    def folders(self):
        return sorted(p.name for p in self.versions.iterdir() if not p.name.startswith('.'))

    def test_keeps_a_self_updated_version_newer_than_the_pin(self):
        self.install('1.4.0', '1.4.0')
        self.install('1.5.20', '1.6.0')  # Updated itself inside the folder it started in.
        self.activate('1.5.20')
        result = self.apply(pin='1.5.30')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('Keeping Antigravity CLI 1.6.0', result.stdout)
        self.assertEqual(self.link.resolve(), self.versions / '1.5.20')
        self.assertEqual(self.folders(), ['1.5.20'])  # Older leftovers are still pruned.
        agy = subprocess.run([self.home / '.local/bin/agy', '--version'], capture_output=True, text=True)
        self.assertEqual(agy.stdout.strip(), '1.6.0')

    def test_keeps_the_pinned_version_when_it_is_active(self):
        self.install('1.5.20', '1.5.20')
        self.install('1.6.0', '1.6.0')
        self.activate('1.6.0')
        result = self.apply(pin='1.6.0')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn('Keeping Antigravity CLI', result.stdout)
        self.assertEqual(self.folders(), ['1.6.0'])

    def test_installs_the_pin_over_an_older_version(self):
        self.install('1.5.20', '1.5.20')
        self.activate('1.5.20')
        result = self.apply(pin='1.6.0')
        # The fixture's download URL is unreachable, so reaching it proves the pin was being installed.
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Download verified Antigravity CLI archive', result.stdout)
        self.assertEqual(self.link.resolve(), self.versions / '1.5.20')  # A failed install changes nothing.


    def test_a_broken_pinned_binary_never_replaces_the_working_one(self):
        self.install('1.5.20', '1.5.20')
        self.activate('1.5.20')
        broken = self.versions / '1.6.0' / 'antigravity'
        broken.parent.mkdir(parents=True)
        broken.write_text('#!/bin/sh\nexit 1\n')
        broken.chmod(0o755)
        result = self.apply(pin='1.6.0')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Verify the pinned Antigravity CLI runs before switching to it', result.stdout)
        self.assertEqual(self.link.resolve(), self.versions / '1.5.20')
        self.assertEqual(self.folders(), ['1.5.20', '1.6.0'])  # Nothing pruned.

if __name__ == '__main__':
    unittest.main()
