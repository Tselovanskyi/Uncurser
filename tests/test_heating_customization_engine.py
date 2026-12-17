"""Minimum-chamber customization, two-file ownership and legacy heat updates."""
import base64
import contextlib
import copy
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from app import engine, mesh, mod_comments, mod_versions, mods
from app.remote import Connection, RemoteWriteOutcomeUnknown
from tests.test_mod_comments_engine import installed
from tests import test_mesh


ROOT = Path(__file__).resolve().parents[1]
FIRMWARE = ROOT / "build/firmware-analysis"


def native_files(version="1.1.7.0"):
    extras = FIRMWARE / version / "rootfs/usr/share/klipper/klippy/extras"
    if not (extras / "pause_resume.py").exists():
        raise unittest.SkipTest("The local native heating fixtures are unavailable")
    return {mods.TARGET: (extras / "pause_resume.py").read_bytes(),
            mods.SD_TARGET: (extras / "virtual_sdcard.py").read_bytes()}


def snapshot(version="1.1.7.0"):
    files = native_files(version)
    sd = engine.MeshSnapshot(files[mods.SD_TARGET], mods.digest(files[mods.SD_TARGET]),
                             mods.SD.inspect(files[mods.SD_TARGET]))
    return engine.Snapshot(files[mods.TARGET], mods.digest(files[mods.TARGET]), mods.inspect_files(files),
        None, None, "", {"native": {"model": "F008", "modelVersion": version}}, "", {}, 0,
        heating_sd=sd)


def firmware_sources(before):
    firmware = engine.network.device_identity(before.status)[1]
    stock = {"available": True, "identity": {"model": "F008", "firmware": firmware},
             "proof": {"verified": True}, "files": {}, "guards": {}}
    for path, data in engine.heating_current(before).items():
        source = "/rom" + path
        stock["files"][path] = {"data": data, "sha256": mods.digest(data),
                               "source": source, "available": True}
        stock["guards"][source] = mods.digest(data)
    return stock


def sync(current):
    current.heating_sd.analysis = mods.SD.inspect(current.heating_sd.data, current.heating_sd.original)
    current.analysis = mods.inspect_files(engine.heating_current(current), engine.heating_originals(current))
    return current


def install(before, pending):
    current = installed(before, pending)
    identity = engine.network.device_identity(current.status)
    for path in mods.FILES:
        value = engine.file_snapshot(current, path)
        if value.original_hash is not None:
            value.original_identity = identity
    return sync(current)


def legacy_install(before):
    version = engine.network.device_identity(before.status)[1]
    data = mod_comments.put(mods.transform(before.data, True), mods.TARGET, "0.1.16", version, mods.TARGET)
    record = {"version": "0.1.16", "firmware": version,
              "undo": mod_versions.capture_changes(mods.TARGET, before.data, data)}
    return install(before, {mods.TARGET: data, mod_versions.TARGET: mod_versions.dump({mods.TARGET: record})})


def rescan(current, *, stock=None):
    documents = {mesh.TARGET: test_mesh.SOURCE,
                 mod_versions.ORIGINAL: b"",
                 mod_versions.MANIFEST: json.dumps(dict(path=mod_versions.TARGET,
                     sha256=mods.digest(b""), absent=True, mode=0o644, uid=0, gid=0)).encode()}
    for filename in mods.FILES:
        module, value = (mods if filename == mods.TARGET else mods.SD), engine.file_snapshot(current, filename)
        documents[filename] = value.data
        if value.original is not None:
            documents[module.ORIGINAL] = value.original
            documents[module.MANIFEST] = json.dumps(dict(path=filename, sha256=value.original_hash,
                mode=0o644, uid=0, gid=0, model="F008", firmware=value.original_identity[1])).encode()
        else:
            documents.pop(module.ORIGINAL, None)
            documents.pop(module.MANIFEST, None)
    documents[mod_versions.TARGET] = current.versions.data
    class Reader:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return None
        def read_session(self):
            return contextlib.nullcontext()
        def prefetch(self, paths):
            pass
        def identity(self):
            return {"history": True}
        def read(self, path):
            data = documents.get(path)
            return None if data is None else {"data": data, "sha256": mods.digest(data)}
        def python(self, program, payload):
            if program != engine.CONFIG_TREE or payload != {"path": mesh.TARGET}:
                raise AssertionError("Unexpected remote maintenance command")
            data = documents[mesh.TARGET]
            return {"files": {mesh.TARGET: {"data": base64.b64encode(data).decode(),
                                          "sha256": mods.digest(data)}}, "patterns": {}}
    reader = Reader()
    with patch.object(engine, "Remote", return_value=reader), \
            patch.object(engine.network, "status", return_value=current.status), \
            patch.object(engine.network, "fluidd_macros", return_value=None), \
            patch.object(engine.storage, "recovery_copies", return_value=()), \
            patch.object(engine.storage, "obsolete_originals", return_value=()), \
            patch.object(engine.stock, "scan", return_value=stock):
        return engine.scan(Connection("192.0.2.1"), ROOT / "build/unused-known-hosts")


class HeatingCustomizationEngineTests(unittest.TestCase):
    def test_initial_minimum_install_records_both_sources_and_exact_undo(self):
        for version in ("1.1.6.4", "1.1.7.0"):
            with self.subTest(firmware=version):
                before = snapshot(version)
                pending = engine.prepare_all(before, True, minimum_desired=True)
                self.assertEqual(set(pending), set(mods.FILES) | {mod_versions.TARGET})
                current = install(before, pending)
                self.assertTrue(current.analysis["enabled"])
                self.assertTrue(current.analysis["minimum"])
                record = mod_versions.load(pending[mod_versions.TARGET])[mods.TARGET]
                self.assertEqual(record["version"], mod_versions.VERSIONS[mods.TARGET])
                self.assertEqual(record["firmware"], version)
                self.assertEqual(set(record["files"]), set(mods.FILES))
                self.assertEqual(mod_versions.undo_files(mods.TARGET, engine.heating_current(current), record),
                                 engine.heating_current(before))
                for path in mods.FILES:
                    self.assertEqual(mod_comments.read(pending[path])[mods.TARGET],
                                     {"version": mod_versions.VERSIONS[mods.TARGET], "firmware": version})

    def test_minimum_only_changes_infer_parent_and_preserve_unrelated_edits(self):
        before = snapshot()
        current = install(before, engine.prepare_all(before, True, minimum_desired=True))
        notes = {mods.TARGET: b"\n# independent pause edit\n",
                 mods.SD_TARGET: b"\n# independent SD edit\n"}
        for path, note in notes.items():
            value = engine.file_snapshot(current, path)
            value.data += note
            value.sha256 = mods.digest(value.data)
        sync(current)
        disabled = engine.prepare_all(current, None, minimum_desired=False, full_risk=True)
        off = install(current, disabled)
        self.assertTrue(off.analysis["enabled"])
        self.assertFalse(off.analysis["minimum"])
        for path, note in notes.items():
            self.assertTrue(engine.file_snapshot(off, path).data.endswith(note))
        enabled = engine.prepare_all(off, None, minimum_desired=True, full_risk=True)
        on = install(off, enabled)
        self.assertTrue(on.analysis["minimum"])
        record = mod_versions.load(enabled[mod_versions.TARGET])[mods.TARGET]
        self.assertEqual(mod_versions.undo_files(mods.TARGET, engine.heating_current(on), record),
                         {path: data + notes[path] for path, data in engine.heating_current(before).items()})

    def test_legacy_single_file_record_updates_to_both_scopes_with_either_setting(self):
        before = snapshot()
        for setting in (False, True):
            with self.subTest(minimum=setting):
                old = legacy_install(before)
                original_record = mod_versions.load(old.versions.data)[mods.TARGET]
                self.assertEqual(mod_versions.file_scope(mods.TARGET, original_record), (mods.TARGET,))
                pending = engine.prepare_all(old, None, update=not setting,
                                            **({"minimum_desired": True} if setting else {}))
                current = install(old, pending)
                self.assertTrue(current.analysis["enabled"])
                self.assertEqual(current.analysis["minimum"], setting)
                record = mod_versions.load(pending[mod_versions.TARGET])[mods.TARGET]
                self.assertEqual(set(record["files"]), set(mods.FILES))
                self.assertEqual(mod_versions.undo_files(mods.TARGET, engine.heating_current(current), record),
                                 engine.heating_current(before))

    def test_legacy_removal_does_not_restore_or_claim_unowned_sd_source(self):
        before = snapshot()
        old = legacy_install(before)
        note = b"\n# SD edit not owned by the old heating mod\n"
        old.heating_sd.data += note
        old.heating_sd.sha256 = mods.digest(old.heating_sd.data)
        sync(old)
        pending = engine.prepare_all(old, False, full_risk=True)
        self.assertEqual(pending[mods.TARGET], before.data)
        self.assertNotIn(mods.SD_TARGET, pending)
        self.assertNotIn(mods.TARGET, mod_versions.load(pending[mod_versions.TARGET]))

    def test_normal_version_update_preserves_enabled_customization(self):
        before = snapshot()
        current = install(before, engine.prepare_all(before, True, minimum_desired=True))
        with patch.dict(mod_versions.VERSIONS, {mods.TARGET: "0.1.20"}):
            pending = engine.prepare_all(current, None, update=True)
            updated = install(current, pending)
            self.assertTrue(updated.analysis["minimum"])
            self.assertEqual(mod_versions.load(pending[mod_versions.TARGET])[mods.TARGET]["version"], "0.1.20")

    def test_fix_issues_reinstall_preserves_minimum_from_surviving_code(self):
        before = snapshot()
        cases = ((False, None), (True, None), (True, mods.TARGET), (True, mods.SD_TARGET))
        for minimum, restored_file in cases:
            with self.subTest(minimum=minimum, restored_file=restored_file):
                current = install(before, engine.prepare_all(before, True, minimum_desired=minimum))
                if restored_file:
                    value = engine.file_snapshot(current, restored_file)
                    value.data = engine.file_snapshot(before, restored_file).data
                    value.sha256 = mods.digest(value.data)
                    sync(current)
                # A cached flag or damaged original must not decide the setting.
                current.analysis["minimum"] = not minimum
                for filename in mods.FILES:
                    engine.file_snapshot(current, filename).original = b"damaged original"
                cleaned = copy.deepcopy(before)
                issues = {mods.TARGET: {"present": True, "available": True, "reinstall": True}}

                def apply_locally(connection, hosts, scanned, **options):
                    if not options.get("repair"):
                        self.assertFalse(options["desired"])
                        self.assertNotIn("minimum_desired", options)
                        return {"snapshot": cleaned, "written": True}
                    self.assertIs(scanned, cleaned)
                    pending = engine.prepare_all(cleaned, options["desired"],
                        repair_targets=options["repair"]["targets"],
                        **({"minimum_desired": options["minimum_desired"]}
                           if "minimum_desired" in options else {}))
                    return {"snapshot": install(cleaned, pending), "written": True}

                with patch.object(engine, "firmware_issues", return_value=issues), \
                        patch.object(engine, "apply", side_effect=apply_locally) as apply:
                    result = engine.fix_issues(Connection("192.0.2.1"), ROOT / "build/unused-known-hosts",
                                               current, reinstall_targets=(mods.TARGET,))
                self.assertEqual(apply.call_count, 2)
                self.assertNotIn("repair_error", result)
                self.assertEqual(result["snapshot"].analysis["minimum"], minimum)

    def test_fix_issues_remove_does_not_reinstall_customization(self):
        before = snapshot()
        current = install(before, engine.prepare_all(before, True, minimum_desired=True))
        issues = {mods.TARGET: {"present": True, "available": True, "reinstall": True}}
        with patch.object(engine, "firmware_issues", return_value=issues), \
                patch.object(engine, "apply", return_value={"snapshot": before, "written": True}) as apply:
            engine.fix_issues(Connection("192.0.2.1"), ROOT / "build/unused-known-hosts", current)
        apply.assert_called_once()
        self.assertFalse(apply.call_args.kwargs["desired"])
        self.assertNotIn("minimum_desired", apply.call_args.kwargs)

    def test_parent_required_and_pending_review_covers_both_files(self):
        before = snapshot()
        with self.assertRaisesRegex(ValueError, "Enable Heat"):
            engine.prepare_all(before, None, minimum_desired=True)
        with self.assertRaisesRegex(ValueError, "Enable Heat"):
            engine.prepare_all(before, False, minimum_desired=True)
        review = engine.difference_all(before, True, minimum_desired=True)
        self.assertIn(mods.TARGET, review)
        self.assertIn(mods.SD_TARGET, review)
        self.assertIn("chamber_minimal_temperature", review)
        self.assertIn("TEMPERATURE_WAIT", review)

    def test_full_restore_uses_both_originals_and_removal_preserves_unrelated_edits(self):
        before = snapshot()
        current = install(before, engine.prepare_all(before, True, minimum_desired=True))
        for path in mods.FILES:
            value = engine.file_snapshot(current, path)
            value.data += b"\n# unrelated user setting\n"
            value.sha256 = mods.digest(value.data)
        sync(current)
        restored = engine.prepare_all(copy.deepcopy(current), None, restore=True)
        self.assertEqual({path: restored[path] for path in mods.FILES}, engine.heating_current(before))
        removed = engine.prepare_all(current, False, full_risk=True)
        self.assertEqual({path: removed[path] for path in mods.FILES},
                         {path: data + b"\n# unrelated user setting\n"
                          for path, data in engine.heating_current(before).items()})
        self.assertNotIn(mods.TARGET, mod_versions.load(removed[mod_versions.TARGET]))

    def test_full_restore_never_orphans_the_sd_owner_when_minimum_is_disabled(self):
        before = snapshot()
        for ledger_present in (True, False):
            with self.subTest(ledger_present=ledger_present):
                current = install(before, engine.prepare_all(before, True, minimum_desired=False))
                self.assertFalse(current.heating_sd.analysis["enabled"])
                current.heating_sd.original = None
                current.heating_sd.original_hash = None
                current.heating_sd.original_identity = None
                if not ledger_present:
                    current.versions.data = None
                    current.versions.sha256 = None
                self.assertTrue(set(mods.FILES).isdisjoint(engine.restorable(current)))
                with self.assertRaisesRegex(ValueError, "No eligible"):
                    engine.prepare_all(current, None, restore=True)
        old = legacy_install(before)
        restored = engine.prepare_all(old, None, restore=True)
        self.assertEqual(restored[mods.TARGET], before.data)
        self.assertNotIn(mods.SD_TARGET, restored)

    def test_scan_preserves_current_setting_legacy_status_and_partial_conflicts(self):
        before = snapshot()
        current = install(before, engine.prepare_all(before, True, minimum_desired=True))
        scanned = rescan(current)
        self.assertTrue(scanned.analysis["enabled"])
        self.assertTrue(scanned.analysis["minimum"])
        self.assertTrue(scanned.analysis["patchable"])
        self.assertFalse(engine.update_statuses(scanned)[mods.TARGET]["needed"])

        old = rescan(legacy_install(before))
        self.assertTrue(old.analysis["enabled"])
        self.assertFalse(old.analysis["minimum"])
        self.assertTrue(old.analysis["patchable"])
        self.assertTrue(engine.update_statuses(old)[mods.TARGET]["needed"])

        current.heating_sd.data = mod_comments.put(before.heating_sd.data, mods.TARGET,
            mod_versions.VERSIONS[mods.TARGET], "1.1.7.0", mods.SD_TARGET)
        current.heating_sd.sha256 = mods.digest(current.heating_sd.data)
        partial = rescan(current)
        self.assertIsNone(partial.analysis["enabled"])
        self.assertEqual(partial.analysis["label"], "Conflict")

    def test_current_firmware_partial_installations_are_offered_in_fix_issues(self):
        before = snapshot()
        stock = firmware_sources(before)
        for reset in mods.FILES:
            for missing in (False, True):
                with self.subTest(path=reset, missing=missing):
                    current = install(before, engine.prepare_all(before, True, minimum_desired=True))
                    value = engine.file_snapshot(current, reset)
                    value.data = None if missing else engine.file_snapshot(before, reset).data
                    value.sha256 = None if missing else mods.digest(value.data)
                    scanned = rescan(current, stock=stock)
                    self.assertIs(scanned.stock, stock)
                    self.assertIsNone(scanned.analysis["enabled"])
                    state = engine.removal_statuses(scanned)[mods.TARGET]
                    self.assertTrue(state["incomplete"], state)
                    self.assertTrue(state["available"], state)
                    issue = engine.firmware_issues(scanned)[mods.TARGET]
                    self.assertEqual(issue["reinstall"], not missing, issue)
                    self.assertEqual(issue["firmware_reason"], "Its installed files are incomplete.")

    def test_intact_heating_does_not_load_firmware_recovery_sources(self):
        before = snapshot()
        for mode in (False, True, "legacy"):
            with self.subTest(mode=mode):
                current = (legacy_install(before) if mode == "legacy" else
                           install(before, engine.prepare_all(before, True, minimum_desired=mode)))
                scanned = rescan(current, stock=firmware_sources(before))
                self.assertIsNone(scanned.stock)
                self.assertNotIn(mods.TARGET, engine.firmware_issues(scanned))

    def test_missing_heating_originals_offer_verified_repair(self):
        before = snapshot()
        for minimum in (False, True):
            for missing in mods.FILES:
                with self.subTest(minimum=minimum, missing=missing):
                    current = install(before, engine.prepare_all(before, True, minimum_desired=minimum))
                    value = engine.file_snapshot(current, missing)
                    value.original = value.original_hash = value.original_identity = None
                    scanned = rescan(current, stock=firmware_sources(before))
                    issue = engine.firmware_issues(scanned)[mods.TARGET]
                    self.assertTrue(issue["available"], issue)
                    self.assertTrue(issue["reinstall"], issue)
                    self.assertFalse(issue["incomplete"], issue)
                    self.assertEqual(issue["firmware_reason"], "Its original backup or absence proof is missing.")
                    self.assertEqual({path: engine.file_snapshot(scanned, path).data for path in mods.FILES},
                                     engine.heating_current(current))
                    scanned.stock = None
                    unresolved = engine.firmware_issues(scanned)[mods.TARGET]
                    self.assertFalse(unresolved["available"], unresolved)
                    self.assertFalse(unresolved["reinstall"], unresolved)

    def test_missing_original_check_respects_legacy_saved_scope(self):
        before = snapshot()
        old = legacy_install(before)
        current = rescan(old, stock=firmware_sources(before))
        self.assertIsNone(current.heating_sd.original)
        self.assertNotIn(mods.TARGET, engine.firmware_issues(current))
        old.original = old.original_hash = old.original_identity = None
        current = rescan(old, stock=firmware_sources(before))
        issue = engine.firmware_issues(current)[mods.TARGET]
        self.assertTrue(issue["available"], issue)
        self.assertTrue(issue["reinstall"], issue)
        self.assertEqual(issue["firmware_reason"], "Its original backup or absence proof is missing.")

    def test_intact_code_missing_comments_and_legacy_scope_are_not_incomplete(self):
        before = snapshot()
        for minimum in (False, True):
            with self.subTest(minimum=minimum):
                current = install(before, engine.prepare_all(before, True, minimum_desired=minimum))
                for path in mods.FILES:
                    value = engine.file_snapshot(current, path)
                    value.data = mod_comments.remove(value.data, mods.TARGET)
                    value.sha256 = mods.digest(value.data)
                state = engine.removal_statuses(current)[mods.TARGET]
                self.assertFalse(state["incomplete"], state)
                self.assertTrue(state["available"], state)
                self.assertNotIn(mods.TARGET, engine.firmware_issues(current))
        old = legacy_install(before)
        old.heating_sd.data = old.heating_sd.sha256 = None
        state = engine.removal_statuses(old)[mods.TARGET]
        self.assertFalse(state["incomplete"], state)
        self.assertTrue(state["available"], state)

    def test_minimum_only_apply_guards_both_sources_and_their_originals(self):
        before = snapshot()
        current = install(before, engine.prepare_all(before, True, minimum_desired=True))
        current.status.update(info={"state": "ready"}, objects={})
        current.status["native"]["deviceState"] = 0
        for filename in mods.FILES:
            for original in (False, True):
                with self.subTest(path=filename, original=original):
                    fresh = copy.deepcopy(current)
                    value = engine.file_snapshot(fresh, filename)
                    if original:
                        value.backup_guards["changed original manifest"] = mods.digest(b"changed")
                    else:
                        value.data += b"\n# changed after scan\n"
                        value.sha256 = mods.digest(value.data)
                    with patch.object(engine, "rescan", return_value=fresh), \
                            patch.object(engine, "Remote") as remote, \
                            self.assertRaisesRegex(RuntimeError, "files changed"):
                        engine.apply(Connection("192.0.2.1"), ROOT / "build/unused-known-hosts",
                                     current, None, minimum_desired=False)
                    remote.assert_not_called()

    def test_printer_error_names_its_real_reason_after_the_rescan(self):
        before = snapshot()
        before.status["native"]["deviceState"] = 0
        before.identity = {"history": True}
        for detail in ("ValueError: Fluidd macro preferences changed; scan again",
                       "ValueError: Apply was interrupted; some changes may remain. Rescan: /example.py"):
            for reconnected in (True, False):
                with self.subTest(detail=detail, reconnected=reconnected):
                    failure = RemoteWriteOutcomeUnknown("generic", resume_if_verified=False)
                    failure.__cause__ = RuntimeError(detail)
                    after = before if reconnected else OSError("offline")
                    with patch.object(engine, "rescan", side_effect=[copy.deepcopy(before), after]), \
                            patch.object(engine, "Remote") as remote, \
                            patch.object(engine.network, "require_idle"), \
                            patch.object(engine.network, "status", return_value=before.status), \
                            self.assertRaises(RemoteWriteOutcomeUnknown) as raised:
                        remote.return_value.__enter__.return_value.python.side_effect = [True, failure]
                        remote.return_value.__exit__.return_value = False
                        engine.apply(Connection("192.0.2.1"), ROOT / "build/unused-known-hosts", before, True)
                    self.assertIn(detail, str(raised.exception))
                    self.assertIs(raised.exception.snapshot, before if reconnected else None)


if __name__ == "__main__":
    unittest.main()
