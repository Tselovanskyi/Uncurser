"""Repair clears orphaned heating customization edits without losing other work."""
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from app import mesh, mods, ui
from app.remote import Connection


PENDING_FIELDS = ("staged", "mesh_staged", "temperature_staged", "screws_staged", "smoothing_staged",
                  "warmup_staged", "kamp_staged", "pa_staged", "restore_pending", "update_enabled", "update_active")


class MinimumPendingRepairTests(unittest.TestCase):
    def window(self, *, staged=None, present=False, enabled=False):
        scanned = SimpleNamespace(storage_cleanup=(), recovery_cleanup=())
        connection = Connection("192.0.2.1")
        after = SimpleNamespace(analysis={"enabled": enabled},
                                _ui_checks={"removals": {mods.TARGET: {"present": present}}})
        window = SimpleNamespace(busy=False, connected=True, closing=False, snapshot=scanned,
            snapshot_connection=(connection.host, connection.username), known_hosts=Path("unused"),
            staged=staged, minimum_staged=True, mesh_staged=False, temperature_staged=True,
            screws_staged=False, smoothing_staged=True, warmup_staged=True, kamp_staged=False,
            pa_staged=True, restore_pending=False, update_enabled=False, update_active=False,
            receive_scan=Mock(), show_write_success=Mock(), apply_button=Mock(), run_task=Mock())
        return window, scanned, connection, after

    def complete(self, window, scanned, connection, after, *, target=mods.TARGET, reinstall=()):
        issues = {target: {"present": True, "available": True, "reinstall": True}}
        with patch.object(ui.engine, "prepare_all", return_value={}), \
                patch.object(ui.engine, "apply") as apply, \
                patch.object(ui.engine, "fix_issues") as repair, \
                patch.object(ui.engine, "Remote") as remote:
            ui.Window.fix_firmware_issues(window, scanned, connection, issues, reinstall_targets=reinstall)
            _, done = window.run_task.call_args.args
            done({"snapshot": after, "message": "Verified", "written": False})
            apply.assert_not_called()
            repair.assert_not_called()
            remote.assert_not_called()

    def test_explicit_removal_clears_customization_before_rescan_and_preserves_other_edits(self):
        window, scanned, connection, after = self.window()
        pending = {field: getattr(window, field) for field in PENDING_FIELDS}
        observed = []
        window.receive_scan.side_effect = lambda *args, **kwargs: observed.append(window.minimum_staged)
        self.complete(window, scanned, connection, after)
        self.assertEqual(observed, [None])
        self.assertIsNone(window.minimum_staged)
        self.assertEqual({field: getattr(window, field) for field in PENDING_FIELDS}, pending)
        window.receive_scan.assert_called_once_with(after, connection, review=False)

    def test_explicit_staged_parent_install_keeps_customization(self):
        window, scanned, connection, after = self.window(staged=True)
        self.complete(window, scanned, connection, after)
        self.assertTrue(window.minimum_staged)
        self.assertTrue(window.staged)

    def test_selected_reinstall_keeps_customization(self):
        window, scanned, connection, after = self.window(present=True, enabled=True)
        self.complete(window, scanned, connection, after, reinstall=(mods.TARGET,))
        self.assertTrue(window.minimum_staged)

    def test_unrelated_repair_keeps_customization(self):
        window, scanned, connection, after = self.window()
        self.complete(window, scanned, connection, after, target=mesh.TARGET)
        self.assertTrue(window.minimum_staged)

    def test_uncertain_parent_presence_does_not_discard_customization(self):
        for present in (True, None):
            for enabled in (False, None):
                with self.subTest(present=present, enabled=enabled):
                    window, scanned, connection, after = self.window(present=present, enabled=enabled)
                    self.complete(window, scanned, connection, after)
                    self.assertTrue(window.minimum_staged)

    def test_verified_absence_clears_edit_even_with_missing_unowned_native_source(self):
        window, scanned, connection, after = self.window(present=False, enabled=None)
        self.complete(window, scanned, connection, after)
        self.assertIsNone(window.minimum_staged)


if __name__ == "__main__":
    unittest.main()
