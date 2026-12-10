"""Check doctor with synthetic command responses and no workstation changes."""
from contextlib import redirect_stdout
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import doctor


class DoctorTests(unittest.TestCase):
    def test_arch_kernel_upgrade_requests_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            modules = Path(directory)
            installed = modules / 'new-release'
            installed.mkdir()
            (installed / 'pkgbase').write_text('linux\n')
            self.assertEqual(doctor.check_kernel_restart(modules, 'new-release'), [])
            problems = doctor.check_kernel_restart(modules, 'old-release')
            self.assertTrue(problems[0].blocking)
            self.assertIn('reboot', problems[0].fix)

    def test_malformed_firmware_response_is_not_reported_as_current(self):
        with patch('doctor.run', return_value=(1, '{"Error":"not available"}')):
            with self.assertRaises(doctor.NotChecked):
                doctor.check_firmware()

    def test_conflict_is_blocking_and_pending_upstream_edit_is_a_tip(self):
        with patch('doctor.sync_status.dotfiles_source', return_value=Path('/unused')), \
                patch('doctor.run', return_value=(0, "MM conflicted\n M upstream")), \
                patch('doctor.chezmoi_conflicts.source_name', return_value='dot_file'):
            conflict, pending = doctor.check_chezmoi_apply()
        self.assertTrue(conflict.blocking)
        self.assertIn('chezmoi diff', conflict.fix)
        self.assertFalse(pending.blocking)
        self.assertIn('upstream', pending.summary)

    def test_main_reports_why_a_check_did_not_run(self):
        def unavailable():
            raise doctor.NotChecked('missing fixture tool')

        checks = [('Firmware', 'firmware is current', unavailable)]
        with patch.object(doctor, 'CHECKS', checks), redirect_stdout(io.StringIO()) as output:
            self.assertEqual(doctor.main([]), 0)
        self.assertIn('not checked (missing fixture tool)', output.getvalue())
        self.assertNotIn('firmware is current', output.getvalue())
