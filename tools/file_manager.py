"""Safe file cleanup analysis, duplicate detection, organization, and Recycle Bin deletion."""

from __future__ import annotations

import hashlib
import shutil
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from send2trash import send2trash

from config.settings import SettingsManager
from core.permissions import PermissionManager
from core.verification import verify_file_exists, verify_file_removed

TEMP_EXTENSIONS = {".tmp", ".temp", ".log", ".bak", ".old", ".crdownload", ".part"}
INSTALLER_EXTENSIONS = {".msi", ".exe"}


@dataclass
class CleanupCandidate:
    name: str
    path: str
    size_bytes: int
    category: str
    reason: str

    @property
    def size_human(self) -> str:
        size = float(self.size_bytes)
        for unit in ("B", "KB", "MB", "GB"):
            if size < 1024 or unit == "GB":
                return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
            size /= 1024
        return f"{self.size_bytes} B"


@dataclass
class CleanupReport:
    folder: str
    total_scanned: int
    candidates: list[CleanupCandidate] = field(default_factory=list)
    total_reclaimable_bytes: int = 0


def _sha256_file(path: Path, chunk_size: int = 65536) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(chunk_size):
            h.update(chunk)
    return h.hexdigest()


def _quick_head_hash(path: Path, sample_bytes: int = 65536) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        h.update(fh.read(sample_bytes))
    return h.hexdigest()


class FileManagerTool:
    """Performs non-destructive analysis and permission-gated file actions."""

    def __init__(self, settings: SettingsManager, permissions: PermissionManager) -> None:
        self.settings = settings
        self.permissions = permissions

    def resolve_folder(self, folder: str) -> Path:
        home = Path.home()
        aliases = {
            "downloads": home / "Downloads",
            "download": home / "Downloads",
            "desktop": home / "Desktop",
            "documents": home / "Documents",
            "pictures": home / "Pictures",
            "projects": self.settings.get_workspace_dir(),
        }
        return aliases.get(folder.strip().lower(), Path(folder).expanduser()).resolve()

    def analyze_cleanup(self, folder: str = "downloads", large_mb: int = 100) -> CleanupReport:
        target = self.resolve_folder(folder)
        if not target.exists() or not target.is_dir():
            return CleanupReport(folder=str(target), total_scanned=0)
        if self.permissions.is_path_blocked(target):
            return CleanupReport(folder=str(target), total_scanned=0)

        files = [p for p in target.iterdir() if p.is_file()]
        candidates: list[CleanupCandidate] = []
        seen_paths: set[str] = set()
        size_groups: dict[int, list[Path]] = defaultdict(list)

        for p in files:
            try:
                size = p.stat().st_size
            except OSError:
                continue

            ext = p.suffix.lower()
            if size == 0:
                candidates.append(CleanupCandidate(p.name, str(p), size, "Empty File", "0-byte empty file"))
                seen_paths.add(str(p))
            elif ext in TEMP_EXTENSIONS or p.name.startswith("~$"):
                candidates.append(
                    CleanupCandidate(p.name, str(p), size, "Temporary File", f"Temporary/partial file ({ext or '~$'})")
                )
                seen_paths.add(str(p))
            elif ext in INSTALLER_EXTENSIONS and target.name.lower() == "downloads":
                candidates.append(
                    CleanupCandidate(p.name, str(p), size, "Installer", "Setup/installer file in Downloads")
                )
                seen_paths.add(str(p))
            elif size >= large_mb * 1024 * 1024:
                candidates.append(
                    CleanupCandidate(p.name, str(p), size, "Large File", f"Large file (>= {large_mb} MB)")
                )
                seen_paths.add(str(p))

            if size > 0:
                size_groups[size].append(p)

        # Duplicate detection: fast 64KB head-hash pre-filter, then full SHA-256 only on collisions
        for size, group in size_groups.items():
            if len(group) < 2:
                continue
            by_head: dict[str, list[Path]] = defaultdict(list)
            for p in group:
                try:
                    by_head[_quick_head_hash(p)].append(p)
                except OSError:
                    continue
            by_hash: dict[str, list[Path]] = defaultdict(list)
            for head_group in by_head.values():
                if len(head_group) < 2:
                    continue
                for p in head_group:
                    try:
                        by_hash[_sha256_file(p)].append(p)
                    except OSError:
                        continue
            for _, dup_list in by_hash.items():
                if len(dup_list) < 2:
                    continue
                # Keep oldest/shortest-named file; flag extras as duplicate candidates
                dup_list.sort(key=lambda x: (len(x.name), x.name))
                original = dup_list[0]
                for extra in dup_list[1:]:
                    if str(extra) not in seen_paths:
                        candidates.append(
                            CleanupCandidate(
                                extra.name,
                                str(extra),
                                size,
                                "Duplicate",
                                f"Exact duplicate (SHA-256) of '{original.name}'",
                            )
                        )
                        seen_paths.add(str(extra))

        total_bytes = sum(c.size_bytes for c in candidates)
        return CleanupReport(
            folder=str(target),
            total_scanned=len(files),
            candidates=candidates,
            total_reclaimable_bytes=total_bytes,
        )

    def delete_to_recycle_bin(self, paths: list[str]) -> dict:
        valid_paths = [str(Path(p).resolve()) for p in paths if Path(p).exists()]
        if not valid_paths:
            return {"ok": False, "deleted": [], "failed": paths, "message": "No valid existing paths provided."}

        decision = self.permissions.check_and_confirm(
            "file_delete",
            f"Move {len(valid_paths)} file(s) to the Windows Recycle Bin",
            details={"count": len(valid_paths)},
            affected_paths=valid_paths,
        )
        if not decision.approved:
            return {"ok": False, "deleted": [], "failed": valid_paths, "message": decision.reason}

        deleted: list[str] = []
        failed: list[str] = []
        for p in valid_paths:
            try:
                send2trash(p)
                ver = verify_file_removed(p)
                if ver.ok:
                    deleted.append(p)
                else:
                    failed.append(p)
            except Exception:
                failed.append(p)

        return {
            "ok": len(failed) == 0 and len(deleted) > 0,
            "deleted": deleted,
            "failed": failed,
            "message": f"Moved {len(deleted)} file(s) to Recycle Bin." + (f" Failed: {len(failed)}." if failed else ""),
        }

    def move_file(self, src: str, dst_folder: str) -> tuple[bool, str]:
        src_p = Path(src).resolve()
        dst_dir = self.resolve_folder(dst_folder)
        if not src_p.exists():
            return False, f"Source not found: {src_p}"

        dst_p = dst_dir / src_p.name
        decision = self.permissions.check_and_confirm(
            "file_move",
            f"Move '{src_p.name}' to '{dst_dir}'",
            affected_paths=[str(src_p), str(dst_p)],
        )
        if not decision.approved:
            return False, decision.reason

        dst_dir.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src_p), str(dst_p))
        ver = verify_file_exists(dst_p)
        return ver.ok, ver.message

    def rename_file(self, src: str, new_name: str) -> tuple[bool, str]:
        src_p = Path(src).resolve()
        if not src_p.exists():
            return False, f"File not found: {src_p}"
        dst_p = src_p.with_name(new_name)
        decision = self.permissions.check_and_confirm(
            "file_rename",
            f"Rename '{src_p.name}' to '{new_name}'",
            affected_paths=[str(src_p), str(dst_p)],
        )
        if not decision.approved:
            return False, decision.reason
        src_p.rename(dst_p)
        ver = verify_file_exists(dst_p)
        return ver.ok, ver.message

    def organize_by_type(self, folder: str) -> tuple[bool, str]:
        target = self.resolve_folder(folder)
        if not target.exists() or not target.is_dir():
            return False, f"Folder not found: {target}"
        files = [p for p in target.iterdir() if p.is_file()]
        if not files:
            return True, f"No loose files to organize in {target}."

        decision = self.permissions.check_and_confirm(
            "file_organize",
            f"Organize {len(files)} file(s) in '{target}' into category subfolders (Documents, Images, Videos, Archives, Code, Other)",
            details={"count": len(files), "folder": str(target)},
            affected_paths=[str(target)],
        )
        if not decision.approved:
            return False, decision.reason

        categories = {
            "Images": {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg"},
            "Documents": {".pdf", ".doc", ".docx", ".txt", ".md", ".xlsx", ".csv", ".pptx"},
            "Videos": {".mp4", ".mkv", ".avi", ".mov", ".webm"},
            "Audio": {".mp3", ".wav", ".flac", ".m4a", ".ogg"},
            "Archives": {".zip", ".rar", ".7z", ".tar", ".gz"},
            "Code": {".py", ".js", ".ts", ".html", ".css", ".json", ".sql"},
        }

        moved = 0
        for f in files:
            ext = f.suffix.lower()
            cat = next((name for name, exts in categories.items() if ext in exts), "Other")
            dest_dir = target / cat
            dest_dir.mkdir(exist_ok=True)
            dest = dest_dir / f.name
            if not dest.exists():
                shutil.move(str(f), str(dest))
                moved += 1
        return True, f"Organized {moved} file(s) inside {target}."
