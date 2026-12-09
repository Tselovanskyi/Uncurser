"""Versioned, reversible edits. No stock printer files are shipped with the app."""

import ast
import hashlib
from dataclasses import dataclass
from . import mod_comments, storage

TARGET = "/usr/share/klipper/klippy/extras/pause_resume.py"
ORIGINAL = storage.original(TARGET)
MANIFEST = ORIGINAL + ".json"
REFERENCE_HASH = "a95b2348f0a65f19b9f64189cb97ea74926296db80411b3d3ce3b4626cb0ef91"
MOD_ID = "early_heat_v1"
SD_TARGET = "/usr/share/klipper/klippy/extras/virtual_sdcard.py"
FILES = (TARGET, SD_TARGET)

# These blocks are additions to the existing class, not a new printer module.
HELPERS = '''    def _uncursed_job(self):
        try:
            with open("/mnt/UDISK/creality/userdata/history/print_history_record.json") as f:
                jobs = json.load(f)["list"]
                return jobs[0] if jobs else {"id": 0}
        except (OSError, ValueError, KeyError, IndexError, TypeError):
            return {}

    def _uncursed_reset(self):
        self._uncursed_job_id = self._uncursed_job().get("id")
        self._uncursed_cancelled = True

    def _uncursed_preheat(self):
        import re, math
        job = self._uncursed_job()
        job_id = job.get("id")
        previous = self._uncursed_job_id
        if job_id is None or previous is None or job_id == previous:
            self._uncursed_job_id = job_id
            return
        try:
            root = os.path.realpath(self.v_sd.sdcard_dirname)
            path = os.path.realpath(job["filename"])
            if os.path.commonpath([root, path]) != root or not path.lower().endswith(".gcode"):
                raise ValueError("job filename is outside the G-code directory")
            bed, chamber, found = None, 0., False
            with open(path, encoding="utf-8-sig") as f:
                for line in f.read(2 * 1024 * 1024).splitlines():
                    command = line.split(";", 1)[0].strip().upper()
                    if not command:
                        continue
                    if re.match(r"^START_PRINT(?:\\s|$)", command):
                        match = re.search(r"\\bBED_TEMP=([-+0-9.E]+)(?:\\s|$)", command)
                        if match:
                            bed = float(match.group(1))
                        found = True
                        break
                    if re.match(r"^(?:G0?[0123]|G28|G29|BED_MESH_CALIBRATE)(?:\\s|[XYZEF]|$)", command):
                        raise ValueError("motion occurs before START_PRINT")
                    if re.match(r"^M(?:140|190|141|191)(?:\\s|S|R|$)", command):
                        match = re.fullmatch(r"(M140|M190|M141|M191)\\s*S\\s*([-+0-9.E]+)", command)
                        if not match:
                            raise ValueError("unsupported startup temperature command")
                        if match.group(1) in ("M140", "M190"):
                            bed = float(match.group(2))
                        else:
                            chamber = float(match.group(2))
            if not found or bed is None:
                raise ValueError("START_PRINT with a bed target was not found")
            heaters = self.printer.lookup_object("heaters")
            for name, target in (("heater_bed", bed), ("chamber_heater", chamber)):
                if not math.isfinite(target) or not 0 <= target <= heaters.lookup_heater(name).max_temp:
                    raise ValueError("invalid %s temperature" % name)
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise self.gcode.error("Uncurser early heating: %s" % error)
        # Consume after validation, before any yielding command.
        self._uncursed_job_id = job_id
        self._uncursed_cancelled = False
        self.gcode.respond_info("Uncurser: job %s early heat, bed=%g chamber=%g" % (job_id, bed, chamber))
        # One G-code lock covers BOTH heater starts and BOTH waits.
        commands = ["M140 S%g" % bed, "M141 S%g" % chamber]
        if bed > 0:
            commands.append("M190 S%g" % bed)
        if chamber > 0:
            commands.append("M191 S%g" % chamber)
        self.gcode.run_script("\\n".join(commands))
        if self._uncursed_cancelled or self.gcode.cancel_pending:
            raise self.gcode.error("Uncurser early heating cancelled")
        self.gcode.respond_info("Uncurser: early temperature waits finished")

'''

# The normal and minimum modes share the same startup implementation. These are
# customizations of the current implementation, not archived mod revisions.
MINIMUM_FOOTER = '''                f.buffer.seek(max(0, os.fstat(f.fileno()).st_size - 524288))
                footer = f.buffer.read().decode("utf-8", "replace")
                blocks = re.findall(r"(?ms)^; CONFIG_BLOCK_START\\r?\\n(.*?)^; CONFIG_BLOCK_END[ \\t]*\\r?$", footer)
                fields = re.findall(r"(?m)^; (chamber_minimal_temperature|single_extruder_multi_material_priming|"
                                    r"filament_start_gcode|multicolor_method) = ([^\\r\\n]*)",
                                    blocks[0]) if len(blocks) == 1 else []
                settings = dict(fields) if len(dict(fields)) == len(fields) else {}
                try:
                    values = [float(value) for value in settings.get("chamber_minimal_temperature", "").split(",")]
                    used = re.findall(r"(?m)^; filament:[ \\t]*(\\d+(?:[ \\t]*,[ \\t]*\\d+)*)[ \\t]*\\r?$", header.split("; HEADER_BLOCK_END", 1)[0])
                    ids = [int(value) - 1 for value in used[0].split(",")] if len(used) == 1 else []
                    index = ids[0] if len(ids) == 1 else None
                    if (index is None and ids and settings.get("single_extruder_multi_material_priming") == "0"
                            and settings.get("multicolor_method", "0") == "0"):
                        prefix = header.split(";LAYER_CHANGE", 1)
                        starts = settings.get("filament_start_gcode", "")
                        quoted = r'"(?:[^"\\\\]|\\\\.)*"'
                        entries = re.findall(quoted, starts)
                        simple = entries and not re.sub(quoted, "", starts).strip("; \\t") and all(
                            not line.strip() or re.fullmatch(r"(?:;.*|M10[49][ \\t]*S[^\\r\\n]+|"
                                r"\\{(?:if|elsif)[ \\t]+[^{}]+\\}|\\{(?:else|endif)[ \\t]*\\})", line.strip(), re.I)
                            for entry in entries for line in json.loads(entry).splitlines())
                        tools = re.findall(r"(?mi)^[ \\t]*T(\\d+)[ \\t]*(?:;[^\\r\\n]*)?\\r?$",
                                           prefix[0]) if len(prefix) == 2 and simple else []
                        index = int(tools[-1]) if tools and int(tools[-1]) in ids else None
                    if index is None and values and all(value == values[0] for value in values):
                        index = 0
                    if index is not None and 0 <= index < len(values) and 0 <= values[index] <= chamber and chamber >= 41:
                        product = self.printer.lookup_object("gcode_macro product_param", None)
                        minimum = values[index] if product is None or values[index] <= product.variables["chamber_temp"] else None
                except (ValueError, TypeError):
                    pass
'''


def _minimum_helpers():
    text = HELPERS.replace('        self._uncursed_cancelled = True\n',
        '        self._uncursed_cancelled = True\n        self._uncursed_minimum_file = None\n', 1)
    text = text.replace('        try:\n            root = os.path.realpath(self.v_sd.sdcard_dirname)\n',
        '        self._uncursed_minimum_file = minimum = None\n        try:\n            root = os.path.realpath(self.v_sd.sdcard_dirname)\n', 1)
    text = text.replace('                for line in f.read(2 * 1024 * 1024).splitlines():\n',
        '                header = f.read(2 * 1024 * 1024)\n                for line in header.splitlines():\n', 1)
    text = text.replace('            if not found or bed is None:\n',
        MINIMUM_FOOTER + '            if not found or bed is None:\n', 1)
    text = text.replace('"Uncurser: job %s early heat, bed=%g chamber=%g" % (job_id, bed, chamber)',
        '"Uncurser: job %s early heat, bed=%g chamber=%g minimum=%s" % (job_id, bed, chamber, minimum)', 1)
    text = text.replace('            commands.append("M191 S%g" % chamber)\n',
        '''            commands.append(('TEMPERATURE_WAIT SENSOR="heater_generic chamber_heater" MINIMUM=%g' % minimum)
                            if minimum is not None else "M191 S%g" % chamber)
''', 1)
    text = text.replace('        self.gcode.run_script("\\n".join(commands))\n',
        '''        with self.gcode.get_mutex():
            heaters.can_break = False
            self.gcode._process_commands(commands, need_ack=False, check_cancel=True)
''', 1)
    return text.replace('        self.gcode.respond_info("Uncurser: early temperature waits finished")\n',
        '''        if minimum is not None:
            if heaters.lookup_heater("chamber_heater").get_temp(self.reactor.monotonic())[0] < minimum:
                raise self.gcode.error("Uncurser: minimum chamber wait was interrupted")
            self._uncursed_minimum_file = path
        self.gcode.respond_info("Uncurser: early temperature waits finished")
''', 1)


MINIMUM_HELPERS = _minimum_helpers()


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def validate(data: bytes):
    mod_comments.read(data)
    ast.parse(data.decode("utf-8-sig"), filename=TARGET, feature_version=(3, 9))


@dataclass(frozen=True)
class Insertion:
    name: str
    anchor: str
    body: str
    before: bool = False

    @property
    def marked(self):
        indent = "    " if self.name == "helpers" else "        "
        return (indent + "# UNCURSER BEGIN " + MOD_ID + ":" + self.name + "\n"
                + self.body + indent + "# UNCURSER END " + MOD_ID + ":" + self.name + "\n")


INSERTIONS = (
    Insertion("connect", "        self.v_sd = self.printer.lookup_object('virtual_sdcard', None)\n", "        self._uncursed_reset()\n"),
    Insertion("preheat", "    def _handle_cancel_request(self, web_request):\n", "        self._uncursed_preheat()\n", True),
    Insertion("cancel", "    def _handle_cancel_request(self, web_request):\n", "        self._uncursed_reset()\n"),
    Insertion("fast_cancel", "    def _handle_fast_response(self, web_request):\n", "        self._uncursed_reset()\n"),
    Insertion("cancel_command", "    def cmd_CANCEL_PRINT(self, gcmd):\n", "        self._uncursed_reset()\n"),
    Insertion("helpers", "    def get_status(self, eventtime):\n", HELPERS, True),
)


def _insertions(minimum=False):
    return tuple(Insertion(ins.name, ins.anchor, MINIMUM_HELPERS if ins.name == "helpers" and minimum else ins.body,
                           ins.before) for ins in INSERTIONS)


def _encode(text, original):
    newline = "\r\n" if b"\r\n" in original else "\n"
    return (b"\xef\xbb\xbf" if original.startswith(b"\xef\xbb\xbf") else b"") + text.replace("\n", newline).encode()


def _strip(data):
    text = data.decode("utf-8-sig").replace("\r\n", "\n")
    code = mod_comments.strip(data).decode("utf-8")
    if "UNCURSER" not in code and "_uncursed_" not in code:
        return data, False, False
    minimum = _insertions(True)[-1].marked in text
    for ins in _insertions(minimum):
        if text.count(ins.marked) != 1:
            raise ValueError("The early-heating modification is partial or has been edited. Automatic reversal is unavailable.")
        text = text.replace(ins.marked, "", 1)
    code = mod_comments.strip(text.encode("utf-8")).decode("utf-8")
    if "_uncursed_" in code or "UNCURSER" in code:
        raise ValueError("Unrecognized Uncurser code remains in this file.")
    return _encode(text, data), True, minimum


def strip_mod(data: bytes) -> tuple[bytes, bool]:
    base, enabled, _ = _strip(data)
    return base, enabled


def transform(data: bytes, enabled: bool, minimum=False) -> bytes:
    if minimum and not enabled:
        raise ValueError("Minimum chamber temperature requires early heating.")
    base, current, current_minimum = _strip(data)
    validate(base)
    if current == enabled and (not enabled or minimum == current_minimum):
        return data
    if not enabled:
        return base
    text = base.decode("utf-8-sig").replace("\r\n", "\n")
    for ins in _insertions(minimum):
        if text.count(ins.anchor) != 1:
            raise ValueError("Cannot locate the unique insertion point: " + ins.name)
        text = text.replace(ins.anchor, ins.marked + ins.anchor if ins.before else ins.anchor + ins.marked, 1)
    result = _encode(text, base)
    validate(result)
    return result


def inspect(data: bytes):
    try:
        base, enabled, minimum = _strip(data)
        validate(base)
        transform(data, not enabled)
        known = digest(mod_comments.strip(base)) == REFERENCE_HASH
        return {"known": known, "enabled": enabled, "minimum": minimum, "patchable": True,
                "label": ("Uncursed" if enabled else "Original") if known else ("Unknown + Uncursed" if enabled else "Unknown"),
                "reason": "" if known else "This file differs from the original reference captured from your printer."}
    except (ValueError, SyntaxError, UnicodeError) as e:
        return {"known": False, "enabled": None, "minimum": None, "patchable": False, "label": "Conflict", "reason": str(e)}


def _marked_sd(name, body, indent):
    return (indent + "# UNCURSER BEGIN " + MOD_ID + ":minimum_" + name + "\n" + body
            + indent + "# UNCURSER END " + MOD_ID + ":minimum_" + name + "\n")


_SD_LOOKUP = "        pause_resume = self.printer.lookup_object('pause_resume')\n"
_SD_LATE = "        toolhead = self.printer.lookup_object('toolhead')\n" + _SD_LOOKUP + "        toolhead.extrude_below_min_temp_err_is_report = False\n"
_SD_START = "        self.print_stats.note_start()\n        gcode_mutex = self.gcode.get_mutex()\n"
_SD_BINDING = '''        pause_resume = self.printer.lookup_object('pause_resume')
        minimum_file = getattr(pause_resume, "_uncursed_minimum_file", None)
        if isinstance(minimum_file, str):
            pause_resume._uncursed_minimum_file = self.current_file if os.path.realpath(self.current_file.name) == minimum_file else None
'''
_SD_CALL = "                    self.gcode.run_script(line)\n"
_SD_DISPATCH = '''                    if getattr(pause_resume, "_uncursed_minimum_file", None) is self.current_file:
                        line = re.sub(r"^(\\s*(?:N\\d+\\s*)?)M191(?=\\s|S|$)", r"\\1M141", line, count=1, flags=re.I)
'''
_SD_EDITS = (
    (_SD_LATE, _SD_LATE.replace(_SD_LOOKUP, "")),
    (_SD_START, _marked_sd("bind", _SD_BINDING, "        ") + _SD_START),
    (_SD_CALL, _marked_sd("dispatch", _SD_DISPATCH, "                    ") + _SD_CALL),
)


class SDModule:
    TARGET = SD_TARGET
    ORIGINAL = storage.original(TARGET)
    MANIFEST = ORIGINAL + ".json"
    REFERENCE_HASH = "6502cd3d51e0c82b95049f374586bc64950fc03f6ff773587dd589c0fdd6cf71"
    REFERENCE_HASHES = frozenset((REFERENCE_HASH, "b6394691414d4de75d6dd2254723e7d5c38c723865085afcdb492d0fa80389d8"))

    @staticmethod
    def strip_mod(data):
        mod_comments.read(data)
        text = data.decode("utf-8-sig").replace("\r\n", "\n")
        current = "# UNCURSER BEGIN " + MOD_ID + ":minimum_" in text
        if current:
            for before, after in _SD_EDITS:
                if text.count(after) != 1:
                    raise ValueError("The minimum-temperature file dispatch modification is partial or has been edited.")
                text = text.replace(after, before, 1)
        if "_uncursed_minimum_file" in text or MOD_ID + ":minimum_" in text:
            raise ValueError("Unrecognized minimum-temperature code remains in virtual_sdcard.py.")
        for before, _ in _SD_EDITS:
            if text.count(before) != 1:
                raise ValueError("Cannot locate the unique native file-dispatch insertion point.")
        ast.parse(text, filename=SD_TARGET, feature_version=(3, 9))
        return _encode(text, data), current

    @classmethod
    def validate(cls, data):
        cls.strip_mod(data)

    @classmethod
    def fingerprint(cls, data):
        base, _ = cls.strip_mod(mod_comments.strip(data))
        return digest(base.decode("utf-8-sig").replace("\r\n", "\n").encode())

    @classmethod
    def inspect(cls, data, original=None):
        try:
            _, enabled = cls.strip_mod(data)
            fingerprint = cls.fingerprint(data)
            known = fingerprint == cls.fingerprint(original) if original is not None else fingerprint in cls.REFERENCE_HASHES
            return {"known": known, "enabled": enabled, "patchable": True,
                    "label": "Uncursed" if known and enabled else "Original" if known else "Unknown",
                    "reason": "" if known else "virtual_sdcard.py differs outside the minimum-temperature customization."}
        except (ValueError, SyntaxError, UnicodeError) as error:
            return {"known": False, "enabled": None, "patchable": False, "label": "Conflict", "reason": str(error)}

    @classmethod
    def transform(cls, data, enabled, original=None):
        base, current = cls.strip_mod(data)
        if current == enabled:
            return data
        if not enabled:
            return base
        text = base.decode("utf-8-sig").replace("\r\n", "\n")
        for before, after in _SD_EDITS:
            text = text.replace(before, after, 1)
        result = _encode(text, base)
        cls.validate(result)
        return result


SD = SDModule()


def inspect_files(files, originals=None):
    if not all(isinstance(files.get(path), bytes) for path in FILES):
        return {"known": False, "enabled": None, "minimum": None, "patchable": False,
                "label": "Conflict", "reason": "Scan both heating-mod files before changing the customization."}
    parent = inspect(files[TARGET])
    dispatch = SD.inspect(files[SD_TARGET], (originals or {}).get(SD_TARGET))
    result = dict(parent, known=parent["known"] and dispatch["known"],
                  patchable=parent["patchable"] and dispatch["patchable"])
    if parent.get("minimum") != dispatch.get("enabled"):
        result.update(enabled=None, minimum=None, patchable=False, label="Conflict",
                      reason="The minimum-temperature customization is incomplete across its two files.")
    elif not result["patchable"]:
        result.update(label="Conflict", reason=parent["reason"] or dispatch["reason"])
    elif not result["known"]:
        result.update(label="Unknown + Uncursed" if parent["enabled"] else "Unknown",
                      reason=parent["reason"] or dispatch["reason"])
    return result


def transform_files(files, enabled, minimum=False):
    return {TARGET: transform(files[TARGET], enabled, minimum),
            SD_TARGET: SD.transform(files[SD_TARGET], enabled and minimum)}


def replacements(filename, before, after):
    """Capture only current owned regions; the engine separately owns stamps."""
    old, new = mod_comments.strip(before), mod_comments.strip(after)
    if old == new:
        return []
    if filename == TARGET:
        analysis = inspect(after)
        if analysis["enabled"] is not True:
            raise ValueError("Capture requires an enabled heating implementation.")
        expected = transform(before, True, analysis["minimum"])
        pairs = [("", ins.marked) for ins in _insertions(analysis["minimum"])]
    elif filename == SD_TARGET:
        expected = SD.transform(before, True)
        pairs = list(_SD_EDITS)
    else:
        raise ValueError("The heating mod does not own this file.")
    if mod_comments.strip(expected) != new:
        raise ValueError("The heating uninstall record would capture unrelated changes.")
    newline = "\r\n" if b"\r\n" in after else "\n"
    return [(a.replace("\n", newline), b.replace("\n", newline)) for a, b in pairs]
