"""Safe, permission-gated code execution utility for JARVIS."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from core.permissions import PermissionManager
from core.verification import VerificationResult, verify_command_exit


def run_python_script(
    script_path: str | Path,
    permissions: PermissionManager,
    timeout: int = 30,
) -> tuple[VerificationResult, str, str]:
    p = Path(script_path).resolve()
    if not p.exists():
        res = verify_command_exit(1, "", f"Script not found: {p}")
        return res, "", f"Script not found: {p}"

    action = "coding_run" if permissions.is_within_workspace(p) else "shell_command"
    decision = permissions.check_and_confirm(
        action,
        f"Execute Python script '{p.name}'",
        affected_paths=[str(p)],
    )
    if not decision.approved:
        res = verify_command_exit(1, "", decision.reason)
        return res, "", decision.reason

    proc = subprocess.run(
        [sys.executable, str(p)],
        cwd=str(p.parent),
        capture_output=True,
        text=True,
        timeout=timeout,
        stdin=subprocess.DEVNULL,
    )
    ver = verify_command_exit(proc.returncode, proc.stdout, proc.stderr)
    return ver, proc.stdout, proc.stderr
