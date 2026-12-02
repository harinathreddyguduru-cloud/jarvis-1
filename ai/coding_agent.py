"""Autonomous coding agent with workspace isolation, error detection, and iterative fixing."""

from __future__ import annotations

import json
import logging
import re
import shlex
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from ai.model_manager import ModelManager
from ai.ollama_client import OllamaError
from ai.prompts import CODING_AGENT_SYSTEM_PROMPT
from config.settings import SettingsManager
from core.permissions import PermissionManager
from core.verification import verify_command_exit, verify_file_exists

logger = logging.getLogger("jarvis.coding_agent")


@dataclass
class CodingResult:
    ok: bool
    project_dir: Path
    created_files: list[str] = field(default_factory=list)
    test_passed: bool = False
    run_passed: bool = False
    stdout: str = ""
    stderr: str = ""
    iterations: int = 0
    message: str = ""


def _extract_json(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        cleaned = cleaned[start : end + 1]
    return json.loads(cleaned)


def _sanitize_project_name(name: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", name.strip().lower()).strip("_")
    return slug or "jarvis_project"


class AutonomousCodingAgent:
    """Generates, executes, tests, and debugs projects inside JARVIS workspace."""

    def __init__(
        self,
        settings: SettingsManager,
        model_manager: ModelManager,
        permissions: PermissionManager,
    ) -> None:
        self.settings = settings
        self.model_manager = model_manager
        self.permissions = permissions

    def _safe_project_path(self, project_dir: Path, rel_path: str) -> Path:
        candidate = (project_dir / rel_path).resolve()
        root = project_dir.resolve()
        if candidate != root and root not in candidate.parents:
            raise ValueError(f"Unsafe relative path escapes project workspace: {rel_path}")
        return candidate

    def _run_subprocess(self, cmd: str, cwd: Path, timeout: int = 45) -> tuple[int, str, str]:
        # Route `python` / `pip` through the active virtual environment interpreter.
        try:
            parts = [p.strip('"\'') for p in shlex.split(cmd.strip(), posix=False)]
        except ValueError:
            parts = cmd.strip().split()
        if not parts:
            return 1, "", "Empty command"
        if parts[0] in ("python", "python3"):
            parts[0] = sys.executable
        elif parts[0] == "pytest":
            parts = [sys.executable, "-m", "pytest", *parts[1:]]
        elif parts[0] == "pip":
            parts = [sys.executable, "-m", "pip", *parts[1:]]

        # Allow only safe developer executables inside project workspace
        allowed_bins = {Path(sys.executable).name.lower(), "node", "npm", "npx"}
        bin_name = Path(parts[0]).name.lower()
        if bin_name not in allowed_bins and parts[0] != sys.executable:
            return 1, "", f"Blocked disallowed executable in coding sandbox: {parts[0]}"

        try:
            proc = subprocess.run(
                parts,
                cwd=str(cwd),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                stdin=subprocess.DEVNULL,
            )
            return proc.returncode, proc.stdout, proc.stderr
        except subprocess.TimeoutExpired as exc:
            return 124, (exc.stdout or ""), f"Command timed out after {timeout}s: {cmd}"
        except OSError as exc:
            return 1, "", f"Failed executing '{cmd}': {exc}"

    def create_and_run_project(
        self,
        project_name: str,
        requirements: str,
        language: str = "python",
        progress_cb: Callable[[str], None] | None = None,
        target_dir: str | Path | None = None,
    ) -> CodingResult:
        slug = _sanitize_project_name(project_name)
        if target_dir:
            project_dir = Path(target_dir).expanduser().resolve()
        else:
            project_dir = (self.settings.get_workspace_dir() / slug).resolve()

        if self.permissions.is_path_blocked(project_dir):
            return CodingResult(
                ok=False,
                project_dir=project_dir,
                message=f"Blocked protected system path: {project_dir}",
            )

        if project_dir.exists() and any(project_dir.iterdir()):
            decision = self.permissions.check_and_confirm(
                "coding_create_project",
                f"Project folder '{project_dir}' already exists. Allow updating/overwriting files inside it?",
                details={"exists": True, "project_dir": str(project_dir)},
                affected_paths=[str(project_dir)],
            )
            if not decision.approved:
                return CodingResult(
                    ok=False,
                    project_dir=project_dir,
                    message=f"Cancelled: {decision.reason}",
                )

        project_dir.mkdir(parents=True, exist_ok=True)
        model = self.model_manager.resolve_model(role="coding")
        if not model:
            return CodingResult(
                ok=False,
                project_dir=project_dir,
                message="No Ollama model is installed yet. Please pull qwen2.5-coder:3b or qwen3:4b first.",
            )

        self.model_manager.prepare_model(model)
        if progress_cb:
            progress_cb(f"Generating {language} project architecture with {model}...")

        num_ctx = int(self.settings.get("ai.max_context_tokens", 8192))
        user_prompt = (
            f"Project name: {slug}\n"
            f"Language: {language}\n"
            f"Requirements:\n{requirements}\n\n"
            "Generate complete, working files and automated tests."
        )
        try:
            raw = self.model_manager.client.chat(
                model=model,
                messages=[
                    {"role": "system", "content": CODING_AGENT_SYSTEM_PROMPT},
                    {"role": "user", "content": user_prompt},
                ],
                temperature=0.2,
                num_ctx=num_ctx,
                num_predict=2048,
                format_json=True,
                think=False,
                **self.model_manager.chat_kwargs(),
            )
            spec = _extract_json(raw)
        except (OllamaError, json.JSONDecodeError, ValueError) as exc:
            return CodingResult(
                ok=False,
                project_dir=project_dir,
                message=f"Failed to generate valid project specification: {exc}",
            )

        files = spec.get("files", {})
        if not isinstance(files, dict) or not files:
            return CodingResult(
                ok=False,
                project_dir=project_dir,
                message="AI did not return any project files.",
            )

        created_files: list[str] = []
        for rel_path, content in files.items():
            target = self._safe_project_path(project_dir, str(rel_path))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(str(content), encoding="utf-8")
            ver = verify_file_exists(target)
            if ver.ok:
                created_files.append(str(target))

        raw_deps = [str(d).strip() for d in spec.get("dependencies", []) if str(d).strip()]
        deps = [d for d in raw_deps if re.match(r"^[a-zA-Z0-9._\-\[\]<>=!,]+$", d) and not d.startswith("-")]
        if deps:
            dep_decision = self.permissions.check_and_confirm(
                "coding_install_deps",
                f"Install Python packages for '{slug}': {', '.join(deps)}",
                details={"dependencies": deps},
                affected_paths=[str(project_dir)],
            )
            if dep_decision.approved:
                if progress_cb:
                    progress_cb(f"Installing dependencies: {', '.join(deps)}...")
                rc, out, err = self._run_subprocess(
                    f"pip install {' '.join(deps)}",
                    cwd=project_dir,
                    timeout=120,
                )
                if rc != 0:
                    return CodingResult(
                        ok=False,
                        project_dir=project_dir,
                        created_files=created_files,
                        stderr=err,
                        message=f"Dependency installation failed: {err[:300]}",
                    )

        test_cmd = str(spec.get("test_command") or "").strip()
        run_cmd = str(spec.get("run_command") or "").strip()

        if test_cmd or run_cmd:
            run_dec = self.permissions.check_and_confirm(
                "coding_run",
                f"Execute generated tests/code for '{slug}' in {project_dir}",
                details={"test_command": test_cmd, "run_command": run_cmd},
                affected_paths=[str(project_dir)],
            )
            if not run_dec.approved:
                return CodingResult(
                    ok=False,
                    project_dir=project_dir,
                    created_files=created_files,
                    message=f"Files created, execution cancelled: {run_dec.reason}",
                )

        max_fix_attempts = 2
        iterations = 0
        test_ok = False
        run_ok = False
        last_out = ""
        last_err = ""

        for attempt in range(max_fix_attempts + 1):
            iterations = attempt + 1
            if progress_cb:
                progress_cb(f"Executing & testing project (attempt {iterations})...")

            if test_cmd:
                rc, out, err = self._run_subprocess(test_cmd, cwd=project_dir)
                last_out, last_err = out, err
                test_ok = verify_command_exit(rc, out, err).ok
            else:
                test_ok = True

            if test_ok and run_cmd:
                rc2, out2, err2 = self._run_subprocess(run_cmd, cwd=project_dir)
                last_out = (last_out + "\n" + out2).strip()
                last_err = (last_err + "\n" + err2).strip()
                run_ok = verify_command_exit(rc2, out2, err2).ok
            else:
                run_ok = test_ok

            if test_ok and run_ok:
                break

            if attempt >= max_fix_attempts:
                break

            if progress_cb:
                progress_cb(f"Detected error; asking {model} to debug and fix...")

            current_snapshot = {
                Path(p).relative_to(project_dir).as_posix(): Path(p).read_text(encoding="utf-8", errors="replace")[:4000]
                for p in created_files[:8]
                if Path(p).exists()
            }
            fix_prompt = (
                f"The project failed during execution/testing.\n"
                f"Test command: {test_cmd}\nRun command: {run_cmd}\n"
                f"STDOUT:\n{last_out[-1500:]}\nSTDERR:\n{last_err[-1500:]}\n"
                f"Current files JSON:\n{json.dumps(current_snapshot)[:8000]}\n"
                "Return the fixed JSON using the exact same schema (only files needing fixes or full files)."
            )
            try:
                fix_raw = self.model_manager.client.chat(
                    model=model,
                    messages=[
                        {"role": "system", "content": CODING_AGENT_SYSTEM_PROMPT},
                        {"role": "user", "content": fix_prompt},
                    ],
                    temperature=0.15,
                    num_ctx=num_ctx,
                    num_predict=2048,
                    format_json=True,
                    think=False,
                    **self.model_manager.chat_kwargs(),
                )
                fix_spec = _extract_json(fix_raw)
                for rel_path, content in (fix_spec.get("files") or {}).items():
                    target = self._safe_project_path(project_dir, str(rel_path))
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(str(content), encoding="utf-8")
                    if str(target) not in created_files:
                        created_files.append(str(target))
                if fix_spec.get("test_command"):
                    test_cmd = str(fix_spec["test_command"]).strip()
                if fix_spec.get("run_command"):
                    run_cmd = str(fix_spec["run_command"]).strip()
            except Exception as exc:
                last_err += f"\nAuto-fix step failed: {exc}"
                break

        overall_ok = test_ok and run_ok
        summary = (
            f"Project '{slug}' created at {project_dir} with {len(created_files)} files. "
            f"Tests {'passed' if test_ok else 'failed'}; Run {'succeeded' if run_ok else 'failed'}."
        )
        return CodingResult(
            ok=overall_ok,
            project_dir=project_dir,
            created_files=created_files,
            test_passed=test_ok,
            run_passed=run_ok,
            stdout=last_out,
            stderr=last_err,
            iterations=iterations,
            message=summary,
        )
