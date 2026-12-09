"""Heating cleanup uses owned regions and current firmware, including old scopes."""
import unittest
from unittest.mock import patch

from app import engine, mod_comments, mod_versions, mods, removal, stock_recovery
from tests.test_chamber_minimum import SD_SOURCE
from tests.test_mods import SOURCE


NATIVE = {mods.TARGET: SOURCE, mods.SD_TARGET: SD_SOURCE}
IDENTITY = ("F008", "1.1.7.0")


def defaults():
    result = {"available": True, "identity": dict(zip(("model", "firmware"), IDENTITY)),
              "files": {}, "guards": {}}
    for path, data in NATIVE.items():
        source = "/rom" + path
        digest = mods.digest(data)
        result["files"][path] = {"data": data, "sha256": digest, "source": source, "available": True}
        result["guards"][source] = digest
    return result


def current(data):
    return {path: engine.MeshSnapshot(value, mods.digest(value) if value is not None else None, {})
            for path, value in data.items()}


def installed(minimum=False, version="0.1.19"):
    data = mods.transform_files(NATIVE, True, minimum)
    return {path: mod_comments.put(value, mods.TARGET, version, IDENTITY[1], path)
            for path, value in data.items()}


class HeatingRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(mods, "REFERENCE_HASH", mods.digest(SOURCE)))
        self.enterContext(patch.object(mods.SD, "REFERENCE_HASHES", frozenset((mods.SD.fingerprint(SD_SOURCE),))))

    def test_header_only_sd_ownership_cleans_up_without_backups(self):
        data = installed()
        self.assertEqual(mod_comments.strip(data[mods.SD_TARGET]), SD_SOURCE)
        plan = stock_recovery.header_plan(current(data), mods.TARGET, defaults(), identity=IDENTITY)
        self.assertEqual(plan["files"], NATIVE)

    def test_missing_unowned_sd_source_does_not_invent_a_heating_installation(self):
        plans = removal.inspect(current({mods.TARGET: SOURCE, mods.SD_TARGET: None}), {})
        self.assertFalse(plans[mods.TARGET]["present"])

    def test_foreign_mod_tags_do_not_claim_heating_or_block_ignore(self):
        from tests.test_heating_customization_engine import snapshot, rescan

        owner = "/custom/new_sd_feature.py"
        for filename in mods.FILES:
            with self.subTest(file=filename):
                before = snapshot()
                native = engine.heating_current(before)
                for path in mods.FILES:
                    value = engine.file_snapshot(before, path)
                    value.original, value.original_hash = native[path], mods.digest(native[path])
                    value.original_identity = IDENTITY
                value = engine.file_snapshot(before, filename)
                value.data = mod_comments.put(value.data + b"\n# UNCURSER BEGIN foreign_feature:settings\n"
                    b"_uncursed_job_history = []\n# UNCURSER END foreign_feature:settings\n",
                    owner, "0.2.0", IDENTITY[1], filename)
                value.sha256 = mods.digest(value.data)
                records = {owner: {"version": "0.2.0", "firmware": IDENTITY[1], "files": {
                    filename: {"undo": mod_versions.capture_changes(owner, native[filename], value.data)}}}}
                ledger = mod_versions.dump(records)
                before.versions = engine.MeshSnapshot(ledger, mods.digest(ledger),
                    {"known": True, "enabled": True, "patchable": True})
                scanned = rescan(before)
                self.assertFalse(engine.removal_statuses(scanned)[mods.TARGET]["present"])
                self.assertEqual(set(engine.firmware_issues(scanned)), {owner})
                scanned.ignored_mods = (owner,)
                self.assertEqual(engine.firmware_issues(scanned), {})
                self.assertEqual(scanned.versions.data, ledger)
                self.assertEqual(engine.file_snapshot(scanned, filename).data, value.data)

    def test_owned_partial_heating_code_remains_detectable_without_source_comments(self):
        for filename in mods.FILES:
            for marker in (b"# UNCURSER BEGIN early_heat_v1:partial\n", b"_uncursed_minimum_file = None\n"):
                with self.subTest(file=filename, marker=marker):
                    data = dict(NATIVE)
                    data[filename] += marker
                    plan = removal.inspect(current(data), {})[mods.TARGET]
                    self.assertTrue(plan["present"])
                    self.assertTrue(plan["incomplete"])
                    self.assertFalse(plan["available"])

    def test_minimum_cleanup_preserves_unrelated_edits_in_both_files(self):
        extra = b"\n# unrelated user edit\n"
        data = {path: value + extra for path, value in installed(True).items()}
        plan = stock_recovery.header_plan(current(data), mods.TARGET, defaults(), identity=IDENTITY)
        self.assertEqual(plan["files"], {path: value + extra for path, value in NATIVE.items()})

    def test_missing_parent_stays_missing_while_surviving_dispatch_is_removed(self):
        data = installed(True)
        data[mods.TARGET] = None
        plan = stock_recovery.header_plan(current(data), mods.TARGET, defaults(), identity=IDENTITY)
        self.assertIsNone(plan["files"][mods.TARGET])
        self.assertEqual(plan["files"][mods.SD_TARGET], SD_SOURCE)
        self.assertTrue(plan["incomplete"])

    def test_restored_parent_does_not_hide_surviving_dispatch(self):
        data = installed(True)
        data[mods.TARGET] = SOURCE
        plans = removal.inspect(current(data), {}, stock=defaults(), identity=IDENTITY, header_fallback=True)
        self.assertTrue(plans[mods.TARGET]["present"])
        self.assertTrue(plans[mods.TARGET]["available"], plans[mods.TARGET])
        self.assertEqual(plans[mods.TARGET]["files"], NATIVE)

    def test_legacy_comment_recovers_only_unchanged_normal_implementation(self):
        data = {mods.TARGET: mod_comments.put(mods.transform(SOURCE, True), mods.TARGET, "0.1.16", IDENTITY[1], mods.TARGET),
                mods.SD_TARGET: SD_SOURCE}
        plan = stock_recovery.header_plan(current(data), mods.TARGET, defaults(), identity=IDENTITY)
        self.assertEqual(plan["files"], NATIVE)
        data[mods.SD_TARGET] = mods.SD.transform(SD_SOURCE, True)
        with self.assertRaisesRegex(ValueError, "revisions"):
            stock_recovery.header_plan(current(data), mods.TARGET, defaults(), identity=IDENTITY)

    def test_legacy_record_removal_does_not_require_unowned_sd_backup(self):
        parent = mods.transform(SOURCE, True)
        record = {"version": "0.1.16", "firmware": IDENTITY[1],
                  "undo": mod_versions.capture_changes(mods.TARGET, SOURCE, parent)}
        for missing in (False, True):
            with self.subTest(missing=missing):
                data = current({mods.TARGET: None if missing else parent,
                                mods.SD_TARGET: b"unrelated sd content\n"})
                data[mods.TARGET].original = SOURCE
                data[mods.TARGET].original_hash = mods.digest(SOURCE)
                plan = removal.inspect(data, {mods.TARGET: record}, stock=defaults(), identity=IDENTITY)[mods.TARGET]
                self.assertTrue(plan["available"], plan)
                self.assertEqual(plan["files"], {mods.TARGET: None if missing else SOURCE})

    def test_saved_record_cleans_sd_after_firmware_restores_parent(self):
        data = installed(True)
        record = engine.capture_heating(NATIVE, data, firmware=IDENTITY[1])
        data[mods.TARGET] = SOURCE
        plan = stock_recovery.plan(current(data), mods.TARGET, defaults(), record)
        self.assertEqual(plan["files"], NATIVE)

    def test_recorded_missing_source_cleanup_preserves_absence_and_unrelated_edits(self):
        extra = b"\n# unrelated source edit\n"
        for missing in mods.FILES:
            with self.subTest(missing=missing):
                data = installed(True)
                record = engine.capture_heating(NATIVE, data, firmware=IDENTITY[1])
                files = current({path: None if path == missing else value + extra
                                 for path, value in data.items()})
                for path, value in files.items():
                    value.original, value.original_hash = NATIVE[path], mods.digest(NATIVE[path])
                plan = removal.inspect(files, {mods.TARGET: record}, stock=defaults(), identity=IDENTITY)[mods.TARGET]
                self.assertTrue(plan["available"], plan)
                self.assertTrue(plan["incomplete"], plan)
                self.assertIsNone(plan["files"][missing])
                survivor = next(path for path in mods.FILES if path != missing)
                self.assertEqual(plan["files"][survivor], NATIVE[survivor] + extra)

    def test_missing_source_cleanup_still_blocks_unreadable_or_edited_survivors(self):
        for missing in mods.FILES:
            for fault in ("unreadable", "not scanned", "owned edit", "owned edit without markers"):
                with self.subTest(missing=missing, fault=fault):
                    data = installed(True)
                    record = engine.capture_heating(NATIVE, data, firmware=IDENTITY[1])
                    files = current(data)
                    for path, value in files.items():
                        value.original, value.original_hash = NATIVE[path], mods.digest(NATIVE[path])
                    files[missing].data = files[missing].sha256 = None
                    if fault == "unreadable":
                        files[missing].sha256 = mods.digest(data[missing])
                    elif fault == "not scanned":
                        del files[missing]
                    else:
                        survivor = next(path for path in mods.FILES if path != missing)
                        before, after = ((b"minimum = values[index]", b"minimum = values[0]")
                                         if survivor == mods.TARGET else (b'r"\\1M141"', b'r"\\1M191"'))
                        self.assertIn(before, files[survivor].data)
                        files[survivor].data = files[survivor].data.replace(before, after, 1)
                        if fault == "owned edit without markers":
                            files[survivor].data = b"".join(line for line in files[survivor].data.splitlines(True)
                                if b"# UNCURSER BEGIN " not in line and b"# UNCURSER END " not in line)
                        files[survivor].sha256 = mods.digest(files[survivor].data)
                    plan = removal.inspect(files, {mods.TARGET: record}, stock=defaults(), identity=IDENTITY)[mods.TARGET]
                    self.assertFalse(plan["available"], plan)
                    self.assertEqual(plan["files"], {})

    def test_edited_owned_dispatch_is_not_removed_by_comment_alone(self):
        data = installed(True)
        data[mods.SD_TARGET] = data[mods.SD_TARGET].replace(b'r"\\1M141"', b'r"\\1M191"')
        with self.assertRaisesRegex(ValueError, "partial|edited"):
            stock_recovery.header_plan(current(data), mods.TARGET, defaults(), identity=IDENTITY)

    def test_recorded_cleanup_rejects_edited_sd_with_originals_or_firmware_sources(self):
        for firmware_recovery in (False, True):
            for remove_markers in (False, True):
                with self.subTest(firmware_recovery=firmware_recovery, remove_markers=remove_markers):
                    data = installed(True)
                    record = engine.capture_heating(NATIVE, data, firmware=IDENTITY[1])
                    data[mods.SD_TARGET] = data[mods.SD_TARGET].replace(b'r"\\1M141"', b'r"\\1M191"')
                    if remove_markers:
                        data[mods.SD_TARGET] = b"".join(line for line in data[mods.SD_TARGET].splitlines(True)
                            if b"# UNCURSER BEGIN " not in line and b"# UNCURSER END " not in line)
                    files = current(data)
                    if not firmware_recovery:
                        for path, value in files.items():
                            value.original, value.original_hash = NATIVE[path], mods.digest(NATIVE[path])
                    plan = removal.inspect(files, {mods.TARGET: record}, stock=defaults(), identity=IDENTITY)[mods.TARGET]
                    self.assertFalse(plan["available"], plan)
                    self.assertEqual(plan["files"], {})


if __name__ == "__main__":
    unittest.main()
