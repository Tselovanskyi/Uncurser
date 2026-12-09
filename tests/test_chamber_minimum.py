"""Focused checks of minimum-temperature selection, ownership and file dispatch."""
import contextlib
import json
from pathlib import Path
import re
import tempfile
import textwrap
import types
import unittest

from app import mod_comments, mods
from tests.test_mods import SOURCE


SD_SOURCE = b'''import os, re
class VirtualSD:
    def work_handler(self, eventtime):
        self.print_stats.note_start()
        gcode_mutex = self.gcode.get_mutex()
        toolhead = self.printer.lookup_object('toolhead')
        pause_resume = self.printer.lookup_object('pause_resume')
        toolhead.extrude_below_min_temp_err_is_report = False
        while False:
            try:
                if False:
                    pass
                else:
                    self.gcode.run_script(line)
            except ValueError:
                break
'''
START = "; filament start gcode\n{if (layer_z > first_layer_height) }\nM104 S[nozzle_temperature]\n{else}\nM104 S[first_layer_temperature]\n{endif}"


class MinimumTests(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parents[1] / "build" / "test-minimum-heating"
        root.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=root)
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        namespace = {}
        exec(mods.transform(SOURCE, True, minimum=True), namespace)
        self.cls = namespace["PauseResume"]

    def printer(self, minimum="40", *, used="1", tools="T0", chamber=50, bed=70,
                temperature=40, priming="0", starts=None, multicolor="0", footer=True):
        fields = {"chamber_minimal_temperature": minimum,
                  "single_extruder_multi_material_priming": priming,
                  "filament_start_gcode": starts if starts is not None else json.dumps(START),
                  "multicolor_method": multicolor}
        header = ("; HEADER_BLOCK_START\n; filament: " + used + "\n; HEADER_BLOCK_END\n"
                  "M141 S%g\nSTART_PRINT BED_TEMP=%g\n%s\n;LAYER_CHANGE\n" % (chamber, bed, tools))
        body = "; CONFIG_BLOCK_START\n" + "".join("; %s = %s\n" % item for item in fields.items()) + "; CONFIG_BLOCK_END\n"
        path = self.folder / "test.gcode"
        path.write_text(header + (body if footer else ""), encoding="utf-8")
        p = self.cls()
        p._uncursed_job_id = 1
        p._uncursed_cancelled = False
        p._uncursed_minimum_file = object()
        p._uncursed_job = lambda: {"id": 2, "filename": str(path)}
        p.v_sd = types.SimpleNamespace(sdcard_dirname=str(self.folder))
        p.reactor = types.SimpleNamespace(monotonic=lambda: 0.)
        p.events = []
        p.state = {"temperature": temperature, "target": 0., "locked": False,
                   "cancel": False, "interrupt": False}
        p.heaters = types.SimpleNamespace(can_break=True)
        chamber_heater = types.SimpleNamespace(max_temp=60.,
            get_temp=lambda now: (p.state["temperature"], p.state["target"]))
        p.heaters.lookup_heater = lambda name: chamber_heater if name == "chamber_heater" else types.SimpleNamespace(max_temp=120.)
        p.printer = types.SimpleNamespace(lookup_object=lambda name, default=None: p.heaters if name == "heaters" else default)

        @contextlib.contextmanager
        def mutex():
            self.assertFalse(p.state["locked"])
            p.state["locked"] = True
            try:
                yield
            finally:
                p.state["locked"] = False

        def execute(commands, *, need_ack, check_cancel):
            self.assertTrue(p.state["locked"])
            self.assertFalse(p.heaters.can_break)
            self.assertFalse(need_ack)
            self.assertTrue(check_cancel)
            p.events.extend(commands)
            for command in commands:
                if command.startswith("M141 S"):
                    p.state["target"] = float(command.split("S")[1])
                if command.startswith("TEMPERATURE_WAIT") and not p.state["interrupt"]:
                    target = float(command.split("MINIMUM=")[1])
                    p.state["temperature"] = max(p.state["temperature"], target)
            if p.state["cancel"]:
                p._uncursed_cancelled = True

        p.gcode = types.SimpleNamespace(error=ValueError, cancel_pending=False, respond_info=lambda value: None,
                                      get_mutex=mutex, _process_commands=execute)
        return p

    def run_minimum(self, **options):
        p = self.printer(**options)
        p._uncursed_preheat()
        return p

    def test_single_used_profile_selects_its_index(self):
        p = self.run_minimum(minimum="25,35,40", used="3", tools="T2")
        self.assertIn('TEMPERATURE_WAIT SENSOR="heater_generic chamber_heater" MINIMUM=40', p.events)
        self.assertEqual(p.state["target"], 50)
        self.assertIsNotNone(p._uncursed_minimum_file)

    def test_multi_used_profiles_select_last_initial_tool(self):
        p = self.run_minimum(minimum="35,30,40", used="1,3", tools="T2\nT0")
        self.assertTrue(any(line.endswith("MINIMUM=35") for line in p.events))

    def test_multifilament_real_default_start_template(self):
        p = self.run_minimum(minimum="35,40", used="1,2", tools="T0\nT1",
                             starts=json.dumps(START) + ";" + json.dumps(START))
        self.assertTrue(any(line.endswith("MINIMUM=40") for line in p.events))

    def test_unsupported_and_invalid_metadata_keeps_target_wait(self):
        cases = ({"minimum": "bad"}, {"minimum": "nan"}, {"minimum": "inf"},
                 {"minimum": "-1"}, {"minimum": "51"}, {"minimum": ""}, {"footer": False},
                 {"minimum": "35,40", "used": "1,2", "priming": "1"},
                 {"minimum": "35,40", "used": "1,2", "starts": json.dumps("T1\n")},
                 {"minimum": "35,40", "used": "1,2", "starts": json.dumps("CUSTOM_MACRO\n")},
                 {"minimum": "35,40", "used": "1,2", "multicolor": "1"},
                 {"minimum": "35,40", "used": "3"})
        for options in cases:
            with self.subTest(options=options):
                p = self.run_minimum(**options)
                self.assertIn("M191 S50", p.events)
                self.assertIsNone(p._uncursed_minimum_file)

    def test_equal_minima_do_not_require_an_index(self):
        p = self.run_minimum(minimum="40,40", used="", tools="")
        self.assertTrue(any(line.endswith("MINIMUM=40") for line in p.events))

    def test_hot_chamber_does_not_cool_and_zero_bed_still_waits(self):
        p = self.run_minimum(temperature=45, bed=0)
        self.assertEqual(p.state["temperature"], 45)
        self.assertEqual(p.state["target"], 50)
        self.assertNotIn("M190 S0", p.events)

    def test_chamber_off_or_cooling_target_never_enables_minimum(self):
        for target in (0, 40):
            with self.subTest(target=target):
                p = self.run_minimum(chamber=target)
                self.assertIsNone(p._uncursed_minimum_file)
                self.assertFalse(any(line.startswith("TEMPERATURE_WAIT") for line in p.events))

    def test_minimum_above_native_product_limit_keeps_native_target_wait(self):
        p = self.printer(chamber=70, minimum="65")
        p.heaters.lookup_heater("chamber_heater").max_temp = 80
        product = types.SimpleNamespace(variables={"chamber_temp": 60})
        p.printer.lookup_object = lambda name, default=None: p.heaters if name == "heaters" else product
        p._uncursed_preheat()
        self.assertIn("M191 S70", p.events)
        self.assertIsNone(p._uncursed_minimum_file)

    def test_cancel_and_interrupted_wait_do_not_publish_eligibility(self):
        p = self.printer()
        p.state["cancel"] = True
        with self.assertRaisesRegex(ValueError, "cancelled"):
            p._uncursed_preheat()
        self.assertIsNone(p._uncursed_minimum_file)
        p = self.printer(temperature=30)
        p.state["interrupt"] = True
        with self.assertRaisesRegex(ValueError, "interrupted"):
            p._uncursed_preheat()
        self.assertIsNone(p._uncursed_minimum_file)

    def test_existing_job_is_not_reset_but_cancel_is(self):
        p = self.run_minimum()
        eligible = p._uncursed_minimum_file
        p._uncursed_preheat()
        self.assertEqual(p._uncursed_minimum_file, eligible)
        p._uncursed_reset()
        self.assertIsNone(p._uncursed_minimum_file)

    def test_reversibility_and_partial_installations(self):
        files = {mods.TARGET: SOURCE, mods.SD_TARGET: SD_SOURCE}
        for minimum in (False, True):
            with self.subTest(minimum=minimum):
                enabled = mods.transform_files(files, True, minimum)
                analysis = mods.inspect_files(enabled)
                self.assertTrue(analysis["patchable"])
                self.assertTrue(analysis["enabled"])
                self.assertEqual(analysis["minimum"], minimum)
                self.assertEqual(mods.transform_files(enabled, False), files)
                for filename in files:
                    restored = enabled[filename].decode()
                    for before, after in reversed(mods.replacements(filename, files[filename], enabled[filename])):
                        self.assertEqual(restored.count(after), 1)
                        restored = restored.replace(after, before, 1)
                    self.assertEqual(restored.encode(), files[filename])
        enabled = mods.transform_files(files, True, True)
        enabled[mods.SD_TARGET] = SD_SOURCE
        self.assertFalse(mods.inspect_files(enabled)["patchable"])

    def test_stamps_and_unrelated_edits_are_preserved(self):
        source = mod_comments.put(SOURCE, mods.TARGET, "0.1.19", "1.1.7.0", mods.TARGET)
        enabled = mods.transform(source, True, True) + b"\n# other customization\n"
        self.assertEqual(mods.transform(enabled, False), source + b"\n# other customization\n")
        sd = mods.SD.transform(SD_SOURCE, True) + b"\n# other customization\n"
        self.assertEqual(mods.SD.transform(sd, False), SD_SOURCE + b"\n# other customization\n")
        with self.assertRaises(ValueError):
            mods.SD.transform(sd.replace(b'\\1M141', b'\\1M140'), False)

    def test_file_binding_prevents_same_path_reload_leakage(self):
        binding = mods._SD_BINDING
        dispatch = mods._SD_DISPATCH
        namespace = {"os": __import__("os"), "re": re}
        exec("def bind(self):\n" + textwrap.indent(textwrap.dedent(binding), "    "), namespace)
        exec("def dispatch(self, pause_resume, line):\n" + textwrap.indent(textwrap.dedent(dispatch), "    ")
             + "    return line\n", namespace)
        path = str(self.folder / "test.gcode")
        p = types.SimpleNamespace(_uncursed_minimum_file=path)
        sd = types.SimpleNamespace(current_file=types.SimpleNamespace(name=path),
                                   printer=types.SimpleNamespace(lookup_object=lambda name: p))
        namespace["bind"](sd)
        original = sd.current_file
        self.assertEqual(namespace["dispatch"](sd, p, "N12 m191S50 ; wait"), "N12 M141S50 ; wait")
        self.assertEqual(namespace["dispatch"](sd, p, "; M191 S50"), "; M191 S50")
        self.assertEqual(namespace["dispatch"](sd, p, "M1910 S50"), "M1910 S50")
        namespace["bind"](sd)
        self.assertEqual(namespace["dispatch"](sd, p, "M191 S50"), "M141 S50")
        sd.current_file = types.SimpleNamespace(name=path)
        namespace["bind"](sd)
        self.assertEqual(namespace["dispatch"](sd, p, "M191 S50"), "M191 S50")
        sd.current_file = original
        self.assertEqual(namespace["dispatch"](sd, p, "M191 S50"), "M141 S50")


if __name__ == "__main__":
    unittest.main()
