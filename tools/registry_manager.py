"""Safe Windows Registry read, search, explanation, backup, modification, and rollback manager."""

from __future__ import annotations

import logging
import subprocess
import winreg
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from config.settings import SettingsManager
from core.permissions import PermissionManager

logger = logging.getLogger("jarvis.registry")

HIVE_MAP: dict[str, tuple[int, str]] = {
    "HKCU": (winreg.HKEY_CURRENT_USER, "HKEY_CURRENT_USER"),
    "HKEY_CURRENT_USER": (winreg.HKEY_CURRENT_USER, "HKEY_CURRENT_USER"),
    "HKLM": (winreg.HKEY_LOCAL_MACHINE, "HKEY_LOCAL_MACHINE"),
    "HKEY_LOCAL_MACHINE": (winreg.HKEY_LOCAL_MACHINE, "HKEY_LOCAL_MACHINE"),
    "HKCR": (winreg.HKEY_CLASSES_ROOT, "HKEY_CLASSES_ROOT"),
    "HKEY_CLASSES_ROOT": (winreg.HKEY_CLASSES_ROOT, "HKEY_CLASSES_ROOT"),
    "HKU": (winreg.HKEY_USERS, "HKEY_USERS"),
    "HKEY_USERS": (winreg.HKEY_USERS, "HKEY_USERS"),
}

COMMON_KEY_EXPLANATIONS: dict[str, str] = {
    "personalize": "Controls Windows Light/Dark mode (AppsUseLightTheme, SystemUsesLightTheme) and taskbar transparency.",
    "run": "Programs listed here launch automatically when the user or Windows signs in.",
    "control panel\\desktop": "Controls desktop wallpaper path, screen saver, mouse hover timing, and DPI scaling behavior.",
    "policies": "Enforces Windows policy restrictions and administrative configuration rules.",
    "environment": "Stores persistent Windows user or system-wide environment variables.",
}


@dataclass
class RegistryActionResult:
    ok: bool
    summary: str
    data: Any = None
    backup_path: str = ""
    verification: str = ""


def _parse_key_path(full_path: str) -> tuple[int, str, str]:
    cleaned = full_path.strip().replace("/", "\\")
    if "\\" not in cleaned:
        raise ValueError(f"Invalid registry path '{full_path}'. Include subkey path e.g. HKCU\\Software\\...")
    hive_str, subkey = cleaned.split("\\", 1)
    hive_key = hive_str.upper()
    if hive_key not in HIVE_MAP:
        raise ValueError(f"Unsupported registry hive '{hive_str}'.")
    hive_const, canonical_hive = HIVE_MAP[hive_key]
    return hive_const, subkey, f"{canonical_hive}\\{subkey}"


def explain_registry_purpose(key_path: str, value_name: str = "") -> str:
    low = key_path.lower()
    for token, desc in COMMON_KEY_EXPLANATIONS.items():
        if token in low:
            return desc
    if value_name:
        return f"Controls Windows/application configuration value '{value_name}' stored at '{key_path}'."
    return f"Stores configuration settings under '{key_path}'."


class RegistryManager:
    """Safely inspects, explains, backs up, updates, verifies, and rolls back Windows Registry keys."""

    def __init__(self, settings: SettingsManager, permissions: PermissionManager) -> None:
        self.settings = settings
        self.permissions = permissions
        self.backup_dir = self.settings.get_data_dir() / "reg_backups"
        self.backup_dir.mkdir(parents=True, exist_ok=True)

    def read_key(self, key_path: str, value_name: str = "") -> RegistryActionResult:
        try:
            hive, subkey, canonical = _parse_key_path(key_path)
            with winreg.OpenKey(hive, subkey, 0, winreg.KEY_READ) as k:
                if value_name:
                    val, rtype = winreg.QueryValueEx(k, value_name)
                    note = explain_registry_purpose(canonical, value_name)
                    return RegistryActionResult(
                        ok=True,
                        summary=f"Registry Value:\nPath: {canonical}\nName: {value_name}\nValue: {val!r} (Type {rtype})\nMeaning: {note}",
                        data={"path": canonical, "name": value_name, "value": val, "type": rtype, "explanation": note},
                        verification="Read live registry value cleanly.",
                    )
                values: dict[str, Any] = {}
                idx = 0
                while idx < 50:
                    try:
                        n, v, _ = winreg.EnumValue(k, idx)
                        values[n or "(Default)"] = v if isinstance(v, (str, int)) else str(v)[:120]
                        idx += 1
                    except OSError:
                        break
                note = explain_registry_purpose(canonical)
                lines = "\n".join(f"  - {kn}: {kv!r}" for kn, kv in values.items()) or "  (no values)"
                return RegistryActionResult(
                    ok=True,
                    summary=f"Registry Key: {canonical}\nMeaning: {note}\nValues ({len(values)}):\n{lines}",
                    data={"path": canonical, "values": values, "explanation": note},
                    verification="Enumerated registry key values cleanly.",
                )
        except Exception as exc:
            return RegistryActionResult(ok=False, summary=f"Failed reading registry '{key_path}': {exc}")

    def search_keys(self, key_path: str, query: str, max_results: int = 15) -> RegistryActionResult:
        q = query.strip().lower()
        if not q:
            return RegistryActionResult(ok=False, summary="Search query is empty.")
        try:
            hive, start_sub, canonical = _parse_key_path(key_path)
        except Exception as exc:
            return RegistryActionResult(ok=False, summary=str(exc))

        matches: list[dict[str, Any]] = []

        def _walk(sub: str, depth: int) -> None:
            if depth > 4 or len(matches) >= max_results:
                return
            try:
                with winreg.OpenKey(hive, sub, 0, winreg.KEY_READ) as k:
                    if q in sub.lower():
                        matches.append({"key": sub, "value_name": "", "data": "(key name match)"})
                    v_idx = 0
                    while v_idx < 100 and len(matches) < max_results:
                        try:
                            vn, vd, _ = winreg.EnumValue(k, v_idx)
                            if q in vn.lower() or q in str(vd).lower():
                                matches.append({"key": sub, "value_name": vn, "data": str(vd)[:120]})
                            v_idx += 1
                        except OSError:
                            break
                    s_idx = 0
                    while s_idx < 60 and len(matches) < max_results:
                        try:
                            child = winreg.EnumKey(k, s_idx)
                            _walk(f"{sub}\\{child}" if sub else child, depth + 1)
                            s_idx += 1
                        except OSError:
                            break
            except OSError:
                return

        _walk(start_sub, 0)
        lines = "\n".join(f"- {m['key']} | {m['value_name']} = {m['data']}" for m in matches) or "No matching registry entries found."
        return RegistryActionResult(
            ok=True,
            summary=f"Registry Search in {canonical} for '{query}' ({len(matches)} match(es)):\n{lines}",
            data=matches,
            verification=f"Searched up to depth 4 under {canonical}.",
        )

    def backup_key(self, canonical_path: str) -> str:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        safe_name = canonical_path.replace("\\", "_").replace(":", "")[-40:]
        out = self.backup_dir / f"reg_{safe_name}_{ts}.reg"
        proc = subprocess.run(
            ["reg", "export", canonical_path, str(out), "/y"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return str(out) if proc.returncode == 0 and out.exists() else ""

    def modify_value(
        self,
        key_path: str,
        value_name: str,
        value_data: str | int,
        value_type: str = "REG_SZ",
    ) -> RegistryActionResult:
        try:
            hive, subkey, canonical = _parse_key_path(key_path)
        except Exception as exc:
            return RegistryActionResult(ok=False, summary=str(exc))

        if not value_name:
            return RegistryActionResult(ok=False, summary="Registry value_name must be explicitly provided.")

        vtype_upper = value_type.strip().upper()
        type_map = {
            "REG_SZ": winreg.REG_SZ,
            "REG_EXPAND_SZ": winreg.REG_EXPAND_SZ,
            "REG_DWORD": winreg.REG_DWORD,
        }
        if vtype_upper not in type_map:
            return RegistryActionResult(ok=False, summary=f"Unsupported Registry value type '{value_type}'. Use REG_SZ, REG_EXPAND_SZ, or REG_DWORD.")
        rtype = type_map[vtype_upper]
        if rtype == winreg.REG_DWORD:
            try:
                parsed_val: str | int = int(str(value_data).strip(), 0)
            except ValueError:
                return RegistryActionResult(ok=False, summary=f"Invalid REG_DWORD integer value: {value_data!r}")
        else:
            parsed_val = str(value_data)
        meaning = explain_registry_purpose(canonical, value_name)

        decision = self.permissions.check_and_confirm(
            "registry_modify",
            f"Modify Windows Registry:\nKey: {canonical}\nValue Name: {value_name}\nNew Value: {parsed_val!r} ({vtype_upper})\nPurpose: {meaning}\nAn automatic .reg backup will be created first.",
            details={"key": canonical, "value_name": value_name, "value_data": str(parsed_val)},
            affected_paths=[canonical],
        )
        if not decision.approved:
            return RegistryActionResult(ok=False, summary=decision.reason)

        key_existed = False
        try:
            with winreg.OpenKey(hive, subkey, 0, winreg.KEY_READ):
                key_existed = True
        except OSError:
            key_existed = False

        backup_file = self.backup_key(canonical)
        if key_existed and not backup_file:
            return RegistryActionResult(
                ok=False,
                summary=f"Refused modifying existing Registry key {canonical} because automatic .reg backup failed.",
            )
        try:
            with winreg.CreateKey(hive, subkey) as k:
                winreg.SetValueEx(k, value_name, 0, rtype, parsed_val)
            with winreg.OpenKey(hive, subkey, 0, winreg.KEY_READ) as k:
                actual, _ = winreg.QueryValueEx(k, value_name)
            ok = (actual == parsed_val)
            return RegistryActionResult(
                ok=ok,
                backup_path=backup_file,
                summary=(
                    f"Updated {canonical}\\{value_name} = {actual!r}.\n"
                    f"Backup saved: {backup_file or '(key was newly created)'}"
                ),
                data={"path": canonical, "name": value_name, "value": actual, "backup": backup_file},
                verification="Re-read modified Registry value and verified match.",
            )
        except PermissionError:
            return RegistryActionResult(
                ok=False,
                backup_path=backup_file,
                summary=f"Access denied writing to {canonical}. Administrator privileges are required for this hive.",
            )
        except Exception as exc:
            return RegistryActionResult(ok=False, backup_path=backup_file, summary=f"Registry write failed: {exc}")

    def rollback_backup(self, backup_path: str) -> RegistryActionResult:
        p = Path(backup_path).resolve()
        if not p.exists() or p.suffix.lower() != ".reg":
            return RegistryActionResult(ok=False, summary=f"Invalid or missing .reg backup file: {p}")
        dec = self.permissions.check_and_confirm(
            "registry_rollback",
            f"Restore Registry backup file: {p.name}",
            details={"backup_path": str(p)},
            affected_paths=[str(p)],
        )
        if not dec.approved:
            return RegistryActionResult(ok=False, summary=dec.reason)
        proc = subprocess.run(
            ["reg", "import", str(p)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return RegistryActionResult(
            ok=proc.returncode == 0,
            summary=f"Restored Registry backup '{p.name}'." if proc.returncode == 0 else f"Rollback failed: {proc.stderr}",
            verification="Executed reg import on verified backup.",
        )
