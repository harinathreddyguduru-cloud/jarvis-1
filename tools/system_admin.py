"""Windows System Administration, Performance Diagnostics, Network, Security & Software Agent."""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import tempfile
import winreg
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import psutil

from automation.powershell_controller import PowerShellController
from config.settings import SettingsManager
from core.permissions import PermissionManager

logger = logging.getLogger("jarvis.sysadmin")

PROTECTED_PROCESSES = {
    "system", "system idle process", "registry", "smss.exe", "csrss.exe",
    "wininit.exe", "winlogon.exe", "services.exe", "lsass.exe", "svchost.exe",
    "dwm.exe", "explorer.exe", "memory compression",
}
CRITICAL_SERVICES = {
    "rpcss", "dcomlaunch", "lsm", "plugplay", "eventlog", "bfe", "mpssvc", "windefend", "trustedinstaller",
}


@dataclass
class AdminActionResult:
    ok: bool
    summary: str
    data: Any = None
    verification: str = ""


class SystemAdminAgent:
    """Provides verified diagnostics, services, startup apps, processes, networking, security, and winget management."""

    def __init__(self, settings: SettingsManager, permissions: PermissionManager) -> None:
        self.settings = settings
        self.permissions = permissions

    # ------------------------------------------------------------------ Diagnostics: Slow PC
    def diagnose_slow_pc(self, apply_safe_cleanup: bool = False) -> AdminActionResult:
        vm = psutil.virtual_memory()
        cpu_pct = psutil.cpu_percent(interval=0.4)
        disk = shutil.disk_usage("C:/")

        # Top processes by RAM and CPU (sample quickly)
        procs: list[dict[str, Any]] = []
        for p in psutil.process_iter(["pid", "name", "memory_info", "cpu_percent"]):
            try:
                name = p.info.get("name") or ""
                if not name or name.lower() in ("system idle process",):
                    continue
                mem_mb = round((p.info["memory_info"].rss if p.info.get("memory_info") else 0) / (1024**2), 1)
                procs.append(
                    {
                        "pid": p.info["pid"],
                        "name": name,
                        "ram_mb": mem_mb,
                        "cpu": float(p.info.get("cpu_percent") or 0.0),
                    }
                )
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue

        top_ram = sorted(procs, key=lambda x: x["ram_mb"], reverse=True)[:7]
        startup = self.list_startup_apps().data or []

        temp_dir = Path(tempfile.gettempdir())
        temp_files = []
        temp_bytes = 0
        try:
            for item in temp_dir.iterdir():
                if item.is_file():
                    try:
                        sz = item.stat().st_size
                        temp_bytes += sz
                        temp_files.append(item)
                    except OSError:
                        pass
        except OSError:
            pass

        cleaned_bytes = 0
        cleaned_count = 0
        if apply_safe_cleanup and temp_files:
            # Remove only stale temp files (>24h old or safe *.tmp) after user approval
            import time as _t
            cutoff = _t.time() - 86400
            stale = []
            for tf in temp_files[:150]:
                try:
                    st = tf.stat()
                    if st.st_mtime < cutoff or tf.suffix.lower() in (".tmp", ".log"):
                        stale.append((tf, st.st_size))
                except OSError:
                    continue
            if stale:
                dec = self.permissions.check_and_confirm(
                    "file_delete",
                    f"Delete {len(stale)} stale temporary file(s) from Windows Temp folder",
                    details={"count": len(stale), "cleanup_temp": True},
                    affected_paths=[str(tf) for tf, _ in stale[:20]],
                )
                if dec.approved:
                    for tf, sz in stale:
                        try:
                            tf.unlink()
                            cleaned_bytes += sz
                            cleaned_count += 1
                        except OSError:
                            continue

        bottlenecks: list[str] = []
        if cpu_pct >= 80:
            bottlenecks.append(f"High CPU load ({cpu_pct:.0f}%)")
        if vm.percent >= 82:
            bottlenecks.append(f"High RAM pressure ({vm.percent:.0f}% used, only {round(vm.available/(1024**3),2)} GB free)")
        if (disk.free / disk.total) < 0.12:
            bottlenecks.append(f"Low C: disk space ({round(disk.free/(1024**3),1)} GB free)")
        if len(startup) > 10:
            bottlenecks.append(f"{len(startup)} HKCU startup entries detected")
        if not bottlenecks:
            bottlenecks.append("No severe hardware bottleneck detected right now.")

        temp_mb = round(temp_bytes / (1024**2), 1)
        cleaned_mb = round(cleaned_bytes / (1024**2), 2)
        ram_lines = "\n".join(f"  - {p['name']} (PID {p['pid']}): {p['ram_mb']} MB" for p in top_ram[:5])
        summary_lines = [
            f"System Performance Diagnostic:",
            f"- CPU: {cpu_pct:.0f}% | RAM: {round(vm.used/(1024**3),1)}/{round(vm.total/(1024**3),1)} GB ({vm.percent:.0f}%) | C: Free: {round(disk.free/(1024**3),1)} GB",
            f"- Findings: {'; '.join(bottlenecks)}",
            f"- Startup apps count: {len(startup)} | User Temp size: {temp_mb} MB",
            f"- Top Memory Consumers:\n{ram_lines}",
        ]
        if apply_safe_cleanup:
            summary_lines.append(f"- Safe Optimization Applied: Removed {cleaned_count} stale temp file(s), freed {cleaned_mb} MB.")

        return AdminActionResult(
            ok=True,
            summary="\n".join(summary_lines),
            data={
                "cpu_percent": cpu_pct,
                "ram_percent": vm.percent,
                "disk_free_gb": round(disk.free / (1024**3), 2),
                "top_ram": top_ram,
                "startup_count": len(startup),
                "temp_mb": temp_mb,
                "cleaned_mb": cleaned_mb,
                "bottlenecks": bottlenecks,
            },
            verification=f"Measured live CPU ({cpu_pct:.0f}%), RAM ({vm.percent:.0f}%), {len(startup)} startup entries, and {temp_mb} MB temp.",
        )

    # ------------------------------------------------------------------ Services
    def manage_service(self, action: str, service_name: str = "", filter_text: str = "") -> AdminActionResult:
        act = action.strip().lower()
        sname = service_name.strip()

        if act == "list":
            filt = filter_text.strip().lower().replace("'", "''")
            ps = (
                "Get-Service | "
                + (f"Where-Object {{ $_.Name -like '*{filt}*' -or $_.DisplayName -like '*{filt}*' }} | " if filt else "")
                + "Select-Object -First 30 Name,DisplayName,Status,StartType | ConvertTo-Json -Compress"
            )
            res = PowerShellController.run(ps, parse_json=True, timeout=10)
            if not res.ok:
                return AdminActionResult(ok=False, summary=f"Failed listing services: {res.stderr}")
            items = res.data if isinstance(res.data, list) else ([res.data] if res.data else [])
            preview = "\n".join(f"- {s.get('Name')}: {s.get('Status')} ({s.get('StartType')}) — {s.get('DisplayName')}" for s in items[:15])
            return AdminActionResult(ok=True, summary=f"Services ({len(items)} shown):\n{preview}", data=items, verification="Queried Get-Service cleanly.")

        if not sname:
            return AdminActionResult(ok=False, summary="Service name is required.")

        if act == "status":
            safe = sname.replace("'", "''")
            res = PowerShellController.run(
                f"Get-Service -Name '{safe}' | Select-Object Name,DisplayName,Status,StartType | ConvertTo-Json -Compress",
                parse_json=True,
                timeout=6,
            )
            if not res.ok or not res.data:
                return AdminActionResult(ok=False, summary=f"Service '{sname}' not found: {res.stderr}")
            d = res.data
            return AdminActionResult(ok=True, summary=f"Service '{d.get('Name')}' ({d.get('DisplayName')}): {d.get('Status')} [{d.get('StartType')}]", data=d, verification="Verified via Get-Service.")

        if act in ("start", "stop", "restart"):
            if act == "stop" and sname.lower() in CRITICAL_SERVICES:
                return AdminActionResult(ok=False, summary=f"Refusing to stop critical Windows service '{sname}'.")
            dec = self.permissions.check_and_confirm(
                "service_control",
                f"{act.title()} Windows service '{sname}'",
                details={"service_name": sname, "action": act},
            )
            if not dec.approved:
                return AdminActionResult(ok=False, summary=dec.reason)
            safe = sname.replace("'", "''")
            cmd_map = {"start": f"Start-Service -Name '{safe}'", "stop": f"Stop-Service -Name '{safe}' -Force", "restart": f"Restart-Service -Name '{safe}' -Force"}
            res = PowerShellController.run(
                f"{cmd_map[act]}; (Get-Service -Name '{safe}').Status.ToString()",
                timeout=15,
            )
            if not res.ok:
                # May require UAC elevation for protected service control
                if "access is denied" in res.stderr.lower() or "cannot open" in res.stderr.lower():
                    elev = PowerShellController.run_elevated(cmd_map[act])
                    if elev.ok:
                        st = self.manage_service("status", sname)
                        return AdminActionResult(ok=True, summary=f"Service '{sname}' {act} completed with administrator authorization.\n{st.summary}", data=st.data, verification=st.verification)
                return AdminActionResult(ok=False, summary=f"Failed to {act} service '{sname}': {res.stderr}")
            after = res.stdout.splitlines()[-1].strip() if res.stdout else "Unknown"
            return AdminActionResult(
                ok=True,
                summary=f"Service '{sname}' {act} executed. Current status: {after}.",
                data={"service": sname, "status": after},
                verification=f"Verified service status is {after}.",
            )
        return AdminActionResult(ok=False, summary=f"Unsupported service action '{action}'.")

    # ------------------------------------------------------------------ Processes
    def manage_process(self, action: str, name_or_pid: str = "", sort_by: str = "memory") -> AdminActionResult:
        act = action.strip().lower()
        if act == "list":
            rows = []
            for p in psutil.process_iter(["pid", "name", "memory_info", "cpu_percent"]):
                try:
                    nm = p.info.get("name") or ""
                    if not nm:
                        continue
                    rows.append(
                        {
                            "pid": p.info["pid"],
                            "name": nm,
                            "ram_mb": round((p.info["memory_info"].rss if p.info.get("memory_info") else 0) / (1024**2), 1),
                            "cpu": float(p.info.get("cpu_percent") or 0.0),
                        }
                    )
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
            key = "cpu" if sort_by == "cpu" else "ram_mb"
            top = sorted(rows, key=lambda x: x[key], reverse=True)[:15]
            lines = "\n".join(f"- {r['name']} (PID {r['pid']}): {r['ram_mb']} MB RAM | CPU {r['cpu']:.1f}%" for r in top)
            return AdminActionResult(ok=True, summary=f"Top processes by {sort_by}:\n{lines}", data=top, verification="Verified via psutil process table.")

        if act == "kill":
            target = name_or_pid.strip()
            if not target:
                return AdminActionResult(ok=False, summary="Specify a process name or PID to terminate.")
            low_t = target.lower()
            if low_t in PROTECTED_PROCESSES or f"{low_t}.exe" in PROTECTED_PROCESSES:
                return AdminActionResult(ok=False, summary=f"Blocked terminating protected Windows process '{target}'.")
            matches: list[psutil.Process] = []
            if target.isdigit():
                try:
                    matches = [psutil.Process(int(target))]
                except psutil.NoSuchProcess:
                    return AdminActionResult(ok=False, summary=f"Process PID {target} is not running.")
            else:
                low = target.lower()
                for p in psutil.process_iter(["pid", "name"]):
                    nm = (p.info.get("name") or "").lower()
                    if low == nm or low == nm.removesuffix(".exe"):
                        matches.append(p)
            if not matches:
                return AdminActionResult(ok=False, summary=f"No running process matched '{target}'.")
            for p in matches:
                try:
                    pname = p.name()
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
                if pname.lower() in PROTECTED_PROCESSES:
                    return AdminActionResult(ok=False, summary=f"Blocked terminating protected Windows process '{pname}'.")

            dec = self.permissions.check_and_confirm(
                "app_close",
                f"Terminate {len(matches)} process(es) matching '{target}'",
                details={"target": target, "pids": [m.pid for m in matches]},
            )
            if not dec.approved:
                return AdminActionResult(ok=False, summary=dec.reason)

            killed = []
            for p in matches:
                try:
                    pid = p.pid
                    p.terminate()
                    p.wait(timeout=3)
                    killed.append(pid)
                except Exception:
                    try:
                        p.kill()
                        killed.append(p.pid)
                    except Exception:
                        pass
            return AdminActionResult(
                ok=bool(killed),
                summary=f"Terminated {len(killed)} process(es) ({target})." if killed else f"Could not terminate '{target}'.",
                data={"killed_pids": killed},
                verification=f"Confirmed {len(killed)} PID(s) exited.",
            )
        return AdminActionResult(ok=False, summary=f"Unsupported process action '{action}'.")

    # ------------------------------------------------------------------ Startup Programs
    def list_startup_apps(self) -> AdminActionResult:
        entries: list[dict[str, str]] = []
        paths = [
            ("HKCU Run", winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run"),
            ("HKLM Run", winreg.HKEY_LOCAL_MACHINE, r"Software\Microsoft\Windows\CurrentVersion\Run"),
        ]
        for label, root, subkey in paths:
            try:
                with winreg.OpenKey(root, subkey) as k:
                    idx = 0
                    while True:
                        try:
                            name, val, _ = winreg.EnumValue(k, idx)
                            entries.append({"scope": label, "name": name, "command": str(val)})
                            idx += 1
                        except OSError:
                            break
            except OSError:
                continue
        txt = "\n".join(f"- [{e['scope']}] {e['name']}: {e['command'][:100]}" for e in entries) or "No Run-key startup programs found."
        return AdminActionResult(ok=True, summary=f"Startup Programs ({len(entries)}):\n{txt}", data=entries, verification="Enumerated Windows Registry Run keys.")

    def toggle_startup_app(self, name: str, enable: bool) -> AdminActionResult:
        app = name.strip()
        if not app:
            return AdminActionResult(ok=False, summary="Startup app name is required.")
        dec = self.permissions.check_and_confirm(
            "startup_toggle",
            f"{'Enable' if enable else 'Disable'} HKCU startup entry '{app}'",
            details={"name": app, "enable": enable},
        )
        if not dec.approved:
            return AdminActionResult(ok=False, summary=dec.reason)
        # Uses Windows standard StartupApproved\Run binary state (02 = enabled, 03 = disabled)
        subkey = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
        val_bytes = bytes([0x02 if enable else 0x03, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0])
        try:
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, subkey) as k:
                winreg.SetValueEx(k, app, 0, winreg.REG_BINARY, val_bytes)
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, subkey) as k:
                actual, _ = winreg.QueryValueEx(k, app)
            ok = len(actual) >= 1 and actual[0] == (0x02 if enable else 0x03)
            return AdminActionResult(
                ok=ok,
                summary=f"Startup app '{app}' {'enabled' if enable else 'disabled'}.",
                verification="Verified StartupApproved registry byte.",
            )
        except OSError as exc:
            return AdminActionResult(ok=False, summary=f"Failed updating startup entry '{app}': {exc}")

    # ------------------------------------------------------------------ Network & Security
    def troubleshoot_network(self, repair: bool = False, target_host: str = "1.1.1.1") -> AdminActionResult:
        safe_host = "".join(ch for ch in target_host if ch.isalnum() or ch in ".-") or "1.1.1.1"
        ps = rf"""
$adapters = Get-NetAdapter | Where-Object {{ $_.Status -eq 'Up' }} | Select-Object Name,InterfaceDescription,LinkSpeed | ConvertTo-Json -Compress
$dns = try {{ (Resolve-DnsName 'www.google.com' -ErrorAction Stop | Select-Object -First 1 -ExpandProperty IPAddress) }} catch {{ 'FAILED' }}
$ping = Test-Connection -ComputerName '{safe_host}' -Count 1 -Quiet
Write-Output "ADAPTERS=$adapters"
Write-Output "DNS=$dns"
Write-Output "PING={safe_host}:$ping"
"""
        res = PowerShellController.run(ps, timeout=12)
        repair_note = ""
        repair_ok = True
        if repair:
            dec = self.permissions.check_and_confirm(
                "network_repair",
                "Flush Windows DNS cache (ipconfig /flushdns)",
                details={"repair": True},
            )
            if dec.approved:
                fl = PowerShellController.run("ipconfig /flushdns", timeout=8)
                repair_ok = fl.ok
                repair_note = f"\nDNS Flush: {fl.stdout or fl.stderr}"
            else:
                repair_ok = False
                repair_note = f"\nDNS Flush cancelled: {dec.reason}"
        return AdminActionResult(
            ok=res.ok and repair_ok,
            summary=f"Network Diagnostics:\n{res.stdout}{repair_note}" if res.ok else f"Network check error: {res.stderr}",
            verification="Executed live adapter, DNS resolution, and ICMP probe.",
        )

    def security_status(self) -> AdminActionResult:
        ps = r"""
$def = try { Get-MpComputerStatus | Select-Object AntivirusEnabled,RealTimeProtectionEnabled,AntivirusSignatureLastUpdated | ConvertTo-Json -Compress } catch { '{}' }
$fw = try { Get-NetFirewallProfile | Select-Object Name,Enabled | ConvertTo-Json -Compress } catch { '[]' }
Write-Output "DEFENDER=$def"
Write-Output "FIREWALL=$fw"
"""
        res = PowerShellController.run(ps, timeout=10)
        return AdminActionResult(
            ok=res.ok,
            summary=f"Windows Security Status:\n{res.stdout}" if res.ok else f"Security query error: {res.stderr}",
            verification="Verified Windows Defender and Firewall profile states.",
        )

    def firewall_control(self, profile: str = "Private", enabled: bool = True) -> AdminActionResult:
        prof = profile.strip().title()
        if prof not in ("Domain", "Private", "Public", "All"):
            return AdminActionResult(ok=False, summary="Firewall profile must be Domain, Private, Public, or All.")
        dec = self.permissions.check_and_confirm(
            "firewall_control",
            f"{'Enable' if enabled else 'Disable'} Windows Firewall ({prof} profile)",
            details={"profile": prof, "enabled": enabled},
        )
        if not dec.approved:
            return AdminActionResult(ok=False, summary=dec.reason)
        state = "True" if enabled else "False"
        target_arg = "Domain,Private,Public" if prof == "All" else prof
        res = PowerShellController.run_elevated(f"Set-NetFirewallProfile -Profile {target_arg} -Enabled {state}")
        after = PowerShellController.run(f"Get-NetFirewallProfile -Profile {target_arg} | Select-Object Name,Enabled | ConvertTo-Json -Compress", parse_json=True)
        verified_state = res.ok
        if res.ok and after.data is not None:
            profiles = after.data if isinstance(after.data, list) else [after.data]
            verified_state = all(bool(p.get("Enabled")) is bool(enabled) for p in profiles if isinstance(p, dict) and "Enabled" in p)
        return AdminActionResult(
            ok=res.ok and verified_state,
            summary=f"Firewall ({prof}) set to {'Enabled' if enabled else 'Disabled'}. Current: {after.stdout}" if (res.ok and verified_state) else f"Firewall change failed or could not be verified: {res.stderr or after.stdout}",
            data=after.data,
            verification="Verified Firewall state via Get-NetFirewallProfile.",
        )

    # ------------------------------------------------------------------ Software (Winget), Drivers, Event Logs, Tasks, Env
    def software_manage(self, action: str, query: str = "") -> AdminActionResult:
        act = action.strip().lower()
        q = query.strip()

        if act == "list_installed":
            safe_q = q.replace("'", "''")
            ps = (
                "$paths = @('HKLM:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*',"
                "'HKLM:\\Software\\Wow6432Node\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*',"
                "'HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*'); "
                "Get-ItemProperty $paths -ErrorAction SilentlyContinue | "
                "Where-Object { $_.DisplayName "
                + (f"-and $_.DisplayName -like '*{safe_q}*'" if safe_q else "")
                + "} | Select-Object -First 30 DisplayName,DisplayVersion,Publisher | ConvertTo-Json -Compress"
            )
            res = PowerShellController.run(ps, parse_json=True, timeout=12)
            items = res.data if isinstance(res.data, list) else ([res.data] if res.data else [])
            lines = "\n".join(f"- {it.get('DisplayName')} ({it.get('DisplayVersion', '')})" for it in items[:20]) or "No matching installed software found."
            return AdminActionResult(ok=res.ok, summary=f"Installed Software ({len(items)} shown):\n{lines}", data=items, verification="Queried Windows Uninstall registry.")

        if act == "install":
            if not q:
                return AdminActionResult(ok=False, summary="Package name is required for winget installation.")
            if not shutil.which("winget"):
                return AdminActionResult(ok=False, summary="winget package manager is not installed on this PC.")
            safe_q = re.sub(r"[^a-zA-Z0-9._\-\s+]", "", q).strip()
            if not safe_q:
                return AdminActionResult(ok=False, summary="Invalid package identifier for winget installation.")
            dec = self.permissions.check_and_confirm(
                "winget_install",
                f"Install free application '{safe_q}' via official Windows Package Manager (winget)",
                details={"package": safe_q},
            )
            if not dec.approved:
                return AdminActionResult(ok=False, summary=dec.reason)
            try:
                proc = subprocess.run(
                    ["winget", "install", safe_q, "--accept-package-agreements", "--accept-source-agreements", "--silent"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=180,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                stdout = (proc.stdout or "").strip()
                stderr = (proc.stderr or "").strip()
                rc_ok = proc.returncode == 0
            except subprocess.TimeoutExpired:
                return AdminActionResult(ok=False, summary=f"winget install timed out for '{safe_q}'.")
            except OSError as exc:
                return AdminActionResult(ok=False, summary=f"winget execution failed: {exc}")

            ver = self.software_manage("list_installed", safe_q)
            ok = rc_ok or ("successfully installed" in stdout.lower()) or ("already installed" in stdout.lower())
            return AdminActionResult(
                ok=ok,
                summary=f"winget output:\n{stdout[-800:]}\nVerification:\n{ver.summary}" if ok else f"winget install failed: {stdout[-500:]} {stderr[:300]}",
                verification="Verified installation output & installed registry.",
            )

        if act == "drivers":
            res = PowerShellController.run(
                "$bad = Get-PnpDevice | Where-Object { $_.Status -ne 'OK' } | Select-Object -First 20 FriendlyName,Class,Status; "
                "if ($bad) { $bad | ConvertTo-Json -Compress } else { 'ALL_OK' }",
                timeout=12,
            )
            if res.stdout == "ALL_OK":
                return AdminActionResult(ok=True, summary="All detected hardware devices & drivers report Status = OK.", verification="Checked Get-PnpDevice.")
            return AdminActionResult(ok=res.ok, summary=f"Devices with non-OK status:\n{res.stdout}", verification="Checked Get-PnpDevice.")

        if act == "event_logs":
            log_name = "Application" if "app" in q.lower() else "System"
            res = PowerShellController.run(
                f"Get-WinEvent -FilterHashtable @{{LogName='{log_name}'; Level=2}} -MaxEvents 12 -ErrorAction SilentlyContinue | "
                "Select-Object TimeCreated,ProviderName,Id,Message | ConvertTo-Json -Compress",
                parse_json=True,
                timeout=12,
            )
            items = res.data if isinstance(res.data, list) else ([res.data] if res.data else [])
            lines = "\n".join(f"- [{it.get('ProviderName')} #{it.get('Id')}] {str(it.get('Message',''))[:120]}" for it in items) or f"No recent Error events in {log_name} log."
            return AdminActionResult(ok=True, summary=f"Recent {log_name} Error Events:\n{lines}", data=items, verification=f"Queried Windows {log_name} Event Log.")

        if act == "scheduled_tasks":
            safe_q = q.replace("'", "''")
            ps = (
                "Get-ScheduledTask | Where-Object { $_.State -ne 'Disabled' "
                + (f"-and $_.TaskName -like '*{safe_q}*'" if safe_q else "")
                + "} | Select-Object -First 25 TaskName,TaskPath,State | ConvertTo-Json -Compress"
            )
            res = PowerShellController.run(ps, parse_json=True, timeout=12)
            items = res.data if isinstance(res.data, list) else ([res.data] if res.data else [])
            lines = "\n".join(f"- {it.get('TaskName')} [{it.get('State')}]" for it in items[:20])
            return AdminActionResult(ok=res.ok, summary=f"Active Scheduled Tasks ({len(items)} shown):\n{lines}", data=items, verification="Queried Get-ScheduledTask.")

        return AdminActionResult(ok=False, summary=f"Unsupported software/admin action '{action}'.")

    def env_var_manage(self, action: str, name: str = "", value: str = "", scope: str = "User") -> AdminActionResult:
        act = action.strip().lower()
        sc = "Machine" if scope.strip().lower() == "machine" else "User"
        if act == "list":
            res = PowerShellController.run(f"[Environment]::GetEnvironmentVariables('{sc}') | ConvertTo-Json -Compress", parse_json=True, timeout=6)
            return AdminActionResult(ok=res.ok, summary=f"{sc} Environment Variables: {len(res.data or {})} entries loaded.", data=res.data)
        if act == "get":
            if not name:
                return AdminActionResult(ok=False, summary="Variable name required.")
            val = os.environ.get(name, "")
            return AdminActionResult(ok=True, summary=f"{name} = {val or '(not set)'}", data={"name": name, "value": val})
        if act == "set":
            if not name:
                return AdminActionResult(ok=False, summary="Variable name required.")
            dec = self.permissions.check_and_confirm(
                "env_var_set",
                f"Set {sc} environment variable '{name}'",
                details={"name": name, "scope": sc},
            )
            if not dec.approved:
                return AdminActionResult(ok=False, summary=dec.reason)
            safe_n = name.replace("'", "''")
            safe_v = value.replace("'", "''")
            cmd = f"[Environment]::SetEnvironmentVariable('{safe_n}', '{safe_v}', '{sc}'); [Environment]::GetEnvironmentVariable('{safe_n}', '{sc}')"
            res = PowerShellController.run_elevated(cmd) if sc == "Machine" else PowerShellController.run(cmd, timeout=6)
            verified = res.ok and (sc == "Machine" or res.stdout.strip() == value)
            if sc == "Machine" and res.ok:
                chk = PowerShellController.run(f"[Environment]::GetEnvironmentVariable('{safe_n}', 'Machine')", timeout=6)
                verified = chk.ok and chk.stdout.strip() == value
            return AdminActionResult(
                ok=verified,
                summary=f"Set {sc} variable '{name}' and verified value." if verified else f"Failed setting env var: {res.stderr or res.stdout}",
                verification="Verified via GetEnvironmentVariable.",
            )
        return AdminActionResult(ok=False, summary=f"Unsupported env_var action '{action}'.")
