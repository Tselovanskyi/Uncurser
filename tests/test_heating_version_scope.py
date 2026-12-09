"""Focused ledger migration checks for the heating customization's file scope."""
import copy
import unittest
from unittest.mock import patch

from app import __version__, mod_comments, mod_versions, mods


SD_TARGET = "/usr/share/klipper/klippy/extras/virtual_sdcard.py"


class HeatingScopeTests(unittest.TestCase):
    def setUp(self):
        # Keep these migration checks independent of printer-source fixtures.
        scope = (mods.TARGET, SD_TARGET)
        self.scopes = patch.dict(mod_versions.FILES, {mods.TARGET: scope})
        self.scopes.start()
        self.addCleanup(self.scopes.stop)

    def legacy(self, revision="0.1.16"):
        return {"version": revision, "firmware": "1.1.7.0",
                "undo": [{"before": "original\n", "after": "installed\n"}]}

    def test_old_single_file_records_remain_readable_and_removable(self):
        for revision in ("0.1.5", "0.1.16", "0.1.18"):
            with self.subTest(revision=revision):
                record = self.legacy(revision)
                self.assertEqual(mod_versions.file_scope(mods.TARGET, record), (mods.TARGET,))
                encoded = mod_versions.dump({mods.TARGET: record})
                self.assertEqual(mod_versions.load(encoded), {mods.TARGET: record})
                current = {mods.TARGET: b"installed\nuser change\n"}
                self.assertEqual(mod_versions.undo_files(mods.TARGET, current, record),
                                 {mods.TARGET: b"original\nuser change\n"})

    def test_legacy_undo_still_requires_exact_contents_and_exact_scope(self):
        record = self.legacy()
        for current in ({mods.TARGET: b"edited\n"}, {mods.TARGET: None},
                        {mods.TARGET: b"installed\n", SD_TARGET: b"untouched\n"}):
            with self.subTest(current=current), self.assertRaises(ValueError):
                mod_versions.undo_files(mods.TARGET, current, record)

    def test_new_single_file_or_partial_scope_records_are_rejected(self):
        for revision in ("0.1.19", "0.1.20"):
            record = self.legacy(revision)
            with self.subTest(revision=revision), self.assertRaises(ValueError):
                mod_versions.dump({mods.TARGET: record})
        for files in ({mods.TARGET: {"undo": self.legacy()["undo"]}},
                      {mods.TARGET: {"undo": self.legacy()["undo"]},
                       SD_TARGET: {"undo": self.legacy()["undo"]},
                       "/tmp/unrelated.py": {"undo": self.legacy()["undo"]}}):
            with self.subTest(files=files), self.assertRaises(ValueError):
                mod_versions.dump({mods.TARGET: {"version": "0.1.19", "files": files}})

    def test_current_record_captures_unchanged_sd_body_with_owned_comment(self):
        original = {mods.TARGET: b"original\n", SD_TARGET: b"stock sd\n"}
        installed = {mods.TARGET: b"installed\n", SD_TARGET: original[SD_TARGET]}
        installed = {path: mod_comments.put(data, mods.TARGET, "0.1.19", "1.1.7.0", path)
                     for path, data in installed.items()}
        record = mod_versions.capture_files(mods.TARGET, original, installed,
            {mods.TARGET: [("original\n", "installed\n")], SD_TARGET: []}, firmware="1.1.7.0")
        self.assertEqual(mod_versions.file_scope(mods.TARGET, record), (mods.TARGET, SD_TARGET))
        self.assertEqual(record["version"], "0.1.19")
        self.assertEqual(mod_versions.undo_files(mods.TARGET, installed, record), original)
        self.assertEqual(len(record["files"][SD_TARGET]["undo"]), 1)

    def test_migrated_record_does_not_mutate_other_mod_records(self):
        other_id = "/custom/unknown.py"
        other = {"version": "9.0.0", "undo": [{"before": "old", "after": "new"}]}
        records = {mods.TARGET: self.legacy(), other_id: copy.deepcopy(other)}
        loaded = mod_versions.load(mod_versions.dump(records))
        mod_versions.undo_files(mods.TARGET, {mods.TARGET: b"installed\n"}, loaded[mods.TARGET])
        self.assertEqual(loaded[other_id], other)

    def test_only_approved_app_and_heating_revisions_change(self):
        self.assertEqual(__version__, "0.1.19")
        self.assertEqual(mod_versions.VERSIONS[mods.TARGET], "0.1.19")
        self.assertEqual(mod_versions.VERSIONS[mod_versions.screws.PYTHON], "0.1.17")
        for module in (mod_versions.mesh, mod_versions.mesh_temperature,
                       mod_versions.smoothing, mod_versions.warmup):
            self.assertEqual(mod_versions.VERSIONS[module.TARGET], "0.1.16")
        for module in (mod_versions.kamp, mod_versions.pa):
            self.assertEqual(mod_versions.VERSIONS[module.TARGET], "0.1.18")


if __name__ == "__main__":
    unittest.main()
