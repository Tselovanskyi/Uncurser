"""Narrow startup repair when newer firmware deletes the helper config."""
import base64
import posixpath
import re

from . import config_blocks, mesh, mod_comments, mods, network, screws, storage
from .remote import (APPLY_BATCH, WRITE_HARD_TIMEOUT, WRITE_IDLE_TIMEOUT,
                     WRITE_VERIFY_WAIT, Remote, RemoteOperationInProgress,
                     RemoteWriteOutcomeUnknown)


def supports_startup_repair(status):
    return (network.firmware_state(status) != "unsupported"
            and tuple(map(int, network.device_identity(status)[1].split("."))) > (1, 1, 6, 4))


def inspect(status, root_file_read, legacy_cfg_read, current_cfg_read):
    if not supports_startup_repair(status):
        return None
    info = status.get("info", {})
    message = info.get("state_message", "")
    match = re.fullmatch(r"Include file '([^'\r\n]+)' does not exist", message.splitlines()[0] if message else "")
    paths = (screws.LEGACY_CONFIG, screws.CONFIG)
    if info.get("state") != "error" or not match or posixpath.normpath(match[1]) not in paths:
        return None
    missing = posixpath.normpath(match[1])
    result = {"available": False, "message": "", "missingpath": missing}
    try:
        if posixpath.normpath(info.get("config_file", "")) != mesh.TARGET:
            raise ValueError("The active printer configuration path could not be verified.")
        objects = status.get("objects", {})
        if (status.get("native", {}).get("deviceState") != 0
                or objects.get("print_stats", {}).get("state") in ("printing", "paused")
                or objects.get("idle_timeout", {}).get("state") == "Printing"
                or objects.get("toolhead", {}).get("G29_flag")):
            raise ValueError("Wait until the printer has stopped before repairing startup.")
        if dict(zip(paths, (legacy_cfg_read, current_cfg_read)))[missing] is not None:
            raise ValueError("The reported missing helper config is now present. Scan again.")
        if not root_file_read or not isinstance(root_file_read.get("data"), bytes):
            raise ValueError("The active printer configuration could not be read safely.")
        before = root_file_read["data"]
        if mods.digest(before) != root_file_read.get("sha256"):
            raise ValueError("The printer configuration checksum is invalid.")
        attrs = {key: root_file_read.get(key) for key in ("mode", "uid", "gid")}
        if any(type(value) is not int or value < 0 for value in attrs.values()) or attrs["mode"] > 0o7777:
            raise ValueError("The printer configuration attributes could not be verified.")
        regular, generated = mesh.split(before)
        code = mod_comments.strip(regular.encode("utf-8")).decode("utf-8")
        remaining, enabled = screws.strip_screws_include(regular)
        block = config_blocks.LEGACY_SCREWS_INCLUDE if missing == screws.LEGACY_CONFIG else config_blocks.SCREWS_INCLUDE
        prefix = code[:len(regular) - len(remaining)]
        if not enabled or prefix.replace("\r\n", "\n") != block:
            raise ValueError("The missing include is not an unchanged Uncurser helper block.")
        for line in remaining.splitlines():
            include = re.fullmatch(r"\s*\[include ([^\]]+)\]\s*(?:[#;].*)?", line)
            if include and posixpath.normpath(posixpath.join(posixpath.dirname(mesh.TARGET), include[1].strip())) in paths:
                raise ValueError("Another helper include needs review before startup can be repaired.")
        mesh.parser(remaining)
        after = (remaining + generated).encode("utf-8")
        removed = prefix.encode("utf-8")
        if before.count(removed) != 1 or before.replace(removed, b"", 1) != after:
            raise ValueError("Startup repair would change unrelated configuration data.")
        leading = before[:before.index(removed)]
        if mod_comments.strip(leading):
            raise ValueError("Only verified metadata may precede the helper include.")
        result.update(available=True, message="The firmware update removed a mod's file.",
                      sha256=root_file_read["sha256"], before=before, after=after, attrs=attrs,
                      removed_prefix=removed, leading_comments=leading)
    except (ValueError, TypeError, UnicodeError) as error:
        result["message"] = str(error)
    return result


def repair(connection, known_hosts, scanned_recovery, progress=lambda message: None):
    if not scanned_recovery or not scanned_recovery.get("available"):
        raise ValueError("Scan the printer and review the startup repair first.")
    progress("Checking the startup error and current configuration…")
    with Remote(connection, known_hosts) as remote:
        root = remote.read(mesh.TARGET)
        legacy = remote.read(screws.LEGACY_CONFIG)
        current = remote.read(screws.CONFIG)
        fresh = inspect(network.status(connection.host), root, legacy, current)
        if not fresh or not fresh["available"]:
            raise ValueError(fresh["message"] if fresh else "The reported startup error changed. Scan again.")
        if any(fresh[key] != scanned_recovery.get(key) for key in ("sha256", "before", "after", "missingpath", "attrs")):
            raise ValueError("Printer files changed after the last scan. Scan again before repairing startup.")
        progress("Saving a recovery copy and removing the missing helper include…")
        prefix = fresh["removed_prefix"]
        response_unknown = False
        try:
            remote.python(APPLY_BATCH, {"files": [{"path": mesh.TARGET, "kind": "config", "recovery": True,
                "backup": storage.ROOT + "/recovery/printer." + fresh["sha256"] + ".txt",
                "expected": fresh["sha256"], "expected_attrs": fresh["attrs"],
                "data": base64.b64encode(fresh["after"]).decode(), "new_hash": mods.digest(fresh["after"]),
                "removed_prefix": base64.b64encode(prefix).decode(),
                "leading_comments": base64.b64encode(fresh["leading_comments"]).decode()}],
                "guards": {fresh["missingpath"]: None}}, timeout=WRITE_IDLE_TIMEOUT,
                hard_timeout=WRITE_HARD_TIMEOUT,
                heartbeat=lambda seconds: progress(f"Writing printer files… ({seconds}s)"),
                write_operation=True)
        except RemoteWriteOutcomeUnknown as error:
            if not error.resume_if_verified:
                raise
            response_unknown = True
            progress("SSH response lost; verifying the startup repair…")
        if response_unknown:
            try:
                remote.wait_for_write_completion(
                    WRITE_VERIFY_WAIT,
                    progress=lambda: progress("Printer-side repair is still running; waiting before verification…"))
            except RemoteOperationInProgress as error:
                raise RemoteWriteOutcomeUnknown(
                    "The printer-side startup repair is still running. Uncurser did not inspect an "
                    "intermediate configuration; wait for it to finish, then scan before restarting.",
                    scan_when_idle=False) from error
            except Exception as error:
                raise RemoteWriteOutcomeUnknown(
                    "The startup repair may have been saved, but the printer could not be checked. "
                    "Scan before restarting or applying another change.") from error
        try:
            saved = remote.read(mesh.TARGET)
        except RemoteOperationInProgress as error:
            if response_unknown:
                raise RemoteWriteOutcomeUnknown(
                    "The printer-side startup repair is still running. Uncurser did not inspect an "
                    "intermediate configuration; wait for it to finish, then scan before restarting.",
                    scan_when_idle=False) from error
            raise
        except Exception as error:
            if isinstance(error, RemoteWriteOutcomeUnknown):
                raise
            if response_unknown:
                raise RemoteWriteOutcomeUnknown(
                    "The startup repair may have been saved, but its result could not be verified. "
                    "Rescan before restarting or applying another change.") from error
            raise
        if not saved or saved["data"] != fresh["after"] or any(saved[key] != fresh["attrs"][key] for key in fresh["attrs"]):
            if response_unknown:
                raise RemoteWriteOutcomeUnknown(
                    "The startup repair response was lost and the saved configuration does not match. "
                    "Rescan before restarting or applying another change.")
            raise RuntimeError("Could not verify startup repair. Scan the printer before restarting it.")
    return {"message": ("Startup repair saved and verified after an SSH response timeout. " if response_unknown else "Startup repair saved. ") +
            "Physically power cycle the printer. The bed screw helper is disabled; other mods have not been changed.",
            "written": True, "power_cycle": True}
