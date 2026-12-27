"""Atomic JSON manifest store, Windows file-lock safe writes, and crash recovery."""

from __future__ import annotations

import json
import os
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import Settings
from .schemas import AssetRecord, ProjectManifest, utc_now_iso


def atomic_write_bytes(target: Path, payload: bytes, retries: int = 6) -> None:
    """Write atomically via temp file + os.replace with WinError 32 retry backoff."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_bytes(payload)
    delay = 0.05
    try:
        for attempt in range(retries):
            try:
                os.replace(tmp, target)
                return
            except PermissionError:
                if attempt == retries - 1:
                    raise
                time.sleep(delay)
                delay = min(delay * 2, 1.0)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def atomic_write_json(target: Path, data: Any) -> None:
    raw = json.dumps(data, indent=2, ensure_ascii=False).encode("utf-8")
    atomic_write_bytes(target, raw)


def is_within_root(candidate: Path, root: Path) -> bool:
    try:
        return candidate.resolve().is_relative_to(root.resolve())
    except (OSError, ValueError):
        return False


class ManifestStore:
    """Manages project manifests in data/projects/<id>/manifest.json and output assets."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.settings.ensure_dirs()

    def project_dir(self, project_id: str) -> Path:
        safe_id = "".join(ch for ch in project_id if ch.isalnum() or ch in "-_")
        if not safe_id or safe_id != project_id:
            raise ValueError(f"Invalid project_id: {project_id!r}")
        p = self.settings.projects_dir / safe_id
        if not is_within_root(p, self.settings.projects_dir):
            raise ValueError("Project path escapes projects_dir")
        return p

    def manifest_path(self, project_id: str) -> Path:
        return self.project_dir(project_id) / "manifest.json"

    def save_project(self, project: ProjectManifest) -> ProjectManifest:
        project.updated_at = utc_now_iso()
        atomic_write_json(self.manifest_path(project.project_id), project.model_dump(mode="json"))
        return project

    def load_project(self, project_id: str) -> ProjectManifest:
        path = self.manifest_path(project_id)
        if not path.exists():
            raise FileNotFoundError(f"Project {project_id} not found")
        data = json.loads(path.read_text(encoding="utf-8"))
        return ProjectManifest.model_validate(data)

    def list_projects(self) -> list[ProjectManifest]:
        projects: list[ProjectManifest] = []
        if not self.settings.projects_dir.exists():
            return projects
        for child in self.settings.projects_dir.iterdir():
            if not child.is_dir():
                continue
            mp = child / "manifest.json"
            if mp.exists():
                try:
                    data = json.loads(mp.read_text(encoding="utf-8"))
                    projects.append(ProjectManifest.model_validate(data))
                except Exception:
                    continue
        projects.sort(key=lambda p: p.updated_at, reverse=True)
        return projects

    def recover_stale_running_states(self) -> int:
        """Startup crash-recovery sweep: reset *_running shot states back to safe resumable states."""
        recovered = 0
        for project in self.list_projects():
            changed = False
            for shot in project.shots:
                if shot.status == "keyframe_running":
                    shot.status = "pending"
                    shot.error = "Recovered after unexpected shutdown."
                    changed = True
                    recovered += 1
                elif shot.status == "motion_running":
                    shot.status = "keyframe_done" if shot.keyframe_path else "pending"
                    shot.error = "Recovered after unexpected shutdown."
                    changed = True
                    recovered += 1
            if changed:
                self.save_project(project)
        return recovered

    def save_output_meta(self, output_file: Path, meta: dict[str, Any]) -> None:
        meta_path = output_file.with_suffix(output_file.suffix + ".meta.json")
        atomic_write_json(meta_path, meta)

    def list_assets(self, source: str | None = None) -> list[AssetRecord]:
        records: list[AssetRecord] = []
        roots: list[tuple[str, Path]] = []
        if source in (None, "output"):
            roots.append(("output", self.settings.outputs_dir))
        if source in (None, "upload"):
            roots.append(("upload", self.settings.uploads_dir))

        img_exts = {".png", ".jpg", ".jpeg", ".webp"}
        vid_exts = {".mp4", ".mov", ".webm", ".mkv"}

        for src_label, root in roots:
            if not root.exists():
                continue
            for item in root.iterdir():
                if not item.is_file():
                    continue
                ext = item.suffix.lower()
                if ext in img_exts:
                    kind = "image"
                elif ext in vid_exts:
                    kind = "video"
                else:
                    continue
                stat = item.stat()
                meta: dict[str, Any] = {}
                meta_path = item.with_suffix(item.suffix + ".meta.json")
                if meta_path.exists():
                    try:
                        meta = json.loads(meta_path.read_text(encoding="utf-8"))
                    except Exception:
                        meta = {}
                rel_id = f"{src_label}:{item.name}"
                records.append(
                    AssetRecord(
                        asset_id=rel_id,
                        filename=item.name,
                        kind=kind,  # type: ignore[arg-type]
                        source=src_label,  # type: ignore[arg-type]
                        url=f"/api/assets/{src_label}/{item.name}",
                        size_bytes=stat.st_size,
                        created_at=(
                            str(meta["created_at"])
                            if meta.get("created_at")
                            else datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat()
                        ),
                        meta=meta,
                    )
                )
        records.sort(key=lambda r: r.created_at, reverse=True)
        return records

    def resolve_asset_path(self, source: str, filename: str) -> Path:
        if source not in ("upload", "output", "project"):
            raise ValueError("Invalid asset source")
        if "/" in filename or "\\" in filename or ".." in filename:
            raise ValueError("Invalid filename")
        if source == "upload":
            root = self.settings.uploads_dir
        elif source == "output":
            root = self.settings.outputs_dir
        else:
            raise ValueError("Use project asset endpoint for project files")
        candidate = root / filename
        if not is_within_root(candidate, root):
            raise ValueError("Path traversal blocked")
        return candidate
