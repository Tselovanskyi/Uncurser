"""Both cleanup paths distinguish restored code from edited wrappers."""
from types import SimpleNamespace
import unittest

from app import mod_comments, removal, stock_recovery


OWNER = "/example.py"
BEFORE = "    native()\n"
AFTER = ("    # UNCURSER BEGIN example:dispatch\n"
         "    if mod_guard:\n"
         "        modded()\n"
         "    native()\n"
         "    # UNCURSER END example:dispatch\n")
NATIVE = "def task():\n" + BEFORE
EXTRA = "\n# unrelated edit\n"
ENTRY = {"undo": [{"before": BEFORE, "after": AFTER}]}


def cleanup(kind, current, reference=NATIVE, entry=ENTRY):
    data, baseline = current.encode(), reference.encode()
    if kind == "original":
        return removal._undo(OWNER, SimpleNamespace(data=data, original=baseline), entry, OWNER)
    return stock_recovery.recorded_undo(data, baseline, entry, OWNER)


class CleanupRegionTests(unittest.TestCase):
    def test_intact_wrapper_is_removed_and_unrelated_edit_survives(self):
        for kind in ("original", "firmware"):
            with self.subTest(path=kind):
                result = cleanup(kind, NATIVE.replace(BEFORE, AFTER) + EXTRA)
                self.assertEqual(result, (NATIVE + EXTRA).encode())

    def test_already_restored_region_is_preserved_with_unrelated_edit(self):
        for kind in ("original", "firmware"):
            with self.subTest(path=kind):
                self.assertEqual(cleanup(kind, NATIVE + EXTRA), (NATIVE + EXTRA).encode())

    def test_edited_wrapper_is_not_mistaken_for_its_retained_native_line(self):
        edited = NATIVE.replace(BEFORE, AFTER.replace("modded()", "changed()")) + EXTRA
        for kind in ("original", "firmware"):
            for markers in (True, False):
                with self.subTest(path=kind, markers=markers):
                    current = edited if markers else "".join(
                        line for line in edited.splitlines(True)
                        if "# UNCURSER BEGIN " not in line and "# UNCURSER END " not in line)
                    with self.assertRaises(ValueError):
                        cleanup(kind, current)

    def test_lines_shared_with_native_code_do_not_look_like_residual_mod_code(self):
        reference = NATIVE + "\ndef stock_function():\n    if mod_guard:\n        modded()\n"
        for kind in ("original", "firmware"):
            with self.subTest(path=kind):
                self.assertEqual(cleanup(kind, reference + EXTRA, reference), (reference + EXTRA).encode())

    def test_lines_shared_with_another_installed_region_do_not_block_cleanup(self):
        other_before, other_after = "    second()\n", "    if mod_guard:\n        other()\n    second()\n"
        reference = NATIVE + other_before
        entry = {"undo": [{"before": other_before, "after": other_after}, *ENTRY["undo"]]}
        installed = reference.replace(other_before, other_after) + EXTRA
        for kind in ("original", "firmware"):
            with self.subTest(path=kind):
                self.assertEqual(cleanup(kind, installed, reference, entry), (reference + EXTRA).encode())
                with self.assertRaises(ValueError):
                    cleanup(kind, installed + "    if mod_guard:\n", reference, entry)

    def test_missing_supplementary_comment_does_not_block_cleanup(self):
        stamped = mod_comments.put(NATIVE.encode(), OWNER, "0.1.19", "1.1.7.0", OWNER)
        header = mod_comments.lines(stamped)[OWNER].decode()
        entry = {"undo": ENTRY["undo"] + [{"before": "", "after": header}]}
        current = NATIVE.replace(BEFORE, AFTER) + EXTRA
        for kind in ("original", "firmware"):
            with self.subTest(path=kind):
                self.assertEqual(cleanup(kind, current, entry=entry), (NATIVE + EXTRA).encode())


if __name__ == "__main__":
    unittest.main()
