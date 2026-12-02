"""Structured, timeout-bounded Windows PowerShell controller for JARVIS."""

from __future__ import annotations

import base64
import json
import logging
import subprocess
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger("jarvis.powershell")


@dataclass
class PsResult:
    ok: bool
    returncode: int
    stdout: str
    stderr: str
    data: Any = None


class PowerShellController:
    """Executes structured PowerShell commands cleanly without interactive hangs or shell leaks."""

    @staticmethod
    def run(script: str, parse_json: bool = False, timeout: int = 15) -> PsResult:
        wrapped = (
            "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
            "$OutputEncoding = [System.Text.Encoding]::UTF8; "
            "$ErrorActionPreference = 'Stop'; "
            "$ProgressPreference = 'SilentlyContinue'; "
            + script
        )
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", wrapped],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            out = (proc.stdout or "").strip()
            err = (proc.stderr or "").strip()
            parsed = None
            if parse_json and out:
                try:
                    parsed = json.loads(out)
                except json.JSONDecodeError:
                    parsed = None
            return PsResult(
                ok=(proc.returncode == 0),
                returncode=proc.returncode,
                stdout=out,
                stderr=err,
                data=parsed,
            )
        except subprocess.TimeoutExpired:
            return PsResult(ok=False, returncode=-1, stdout="", stderr=f"PowerShell timed out after {timeout}s.")
        except Exception as exc:
            logger.warning("PowerShell execution error: %s", exc)
            return PsResult(ok=False, returncode=-1, stdout="", stderr=str(exc))

    @staticmethod
    def run_elevated(command: str, timeout: int = 60) -> PsResult:
        """
        Launch a legitimate Windows UAC prompt via Start-Process -Verb RunAs when explicitly
        authorized by the user. Never attempts to bypass UAC.
        """
        encoded = base64.b64encode(command.encode("utf-16le")).decode("ascii")
        ps = (
            "$p = Start-Process -FilePath 'powershell.exe' "
            f"-ArgumentList @('-NoProfile','-ExecutionPolicy','Bypass','-EncodedCommand','{encoded}') "
            "-Verb RunAs -PassThru -Wait; "
            "if ($null -eq $p -or $null -eq $p.ExitCode) { Write-Output 'NO_EXIT_CODE' } else { Write-Output $p.ExitCode }"
        )
        res = PowerShellController.run(ps, parse_json=False, timeout=timeout)
        if not res.ok:
            return res
        lines = [ln.strip() for ln in res.stdout.splitlines() if ln.strip()]
        if not lines:
            return PsResult(ok=False, returncode=-1, stdout=res.stdout, stderr=res.stderr or "Elevated command returned no exit code.")
        try:
            exit_code = int(lines[-1])
        except ValueError:
            return PsResult(ok=False, returncode=-1, stdout=res.stdout, stderr=res.stderr or f"Unparseable elevated exit code: {lines[-1]}")
        return PsResult(
            ok=(exit_code == 0),
            returncode=exit_code,
            stdout=res.stdout,
            stderr=res.stderr,
        )
