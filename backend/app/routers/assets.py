"""Secure streaming media upload & asset serving (magic-byte check, size cap, nosniff, is_file guard)."""

from __future__ import annotations

import os
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from PIL import Image

from ..schemas import AssetRecord, utc_now_iso
from .security import verify_session_token

# Magic-byte signatures (reject SVG/HTML/executables completely!)
_ALLOWED_IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp"}
_ALLOWED_VIDEO_EXT = {".mp4", ".mov", ".webm", ".mkv"}


def _detect_media_kind(head: bytes, ext: str) -> str | None:
    low = head.lstrip()[:64].lower()
    if low.startswith(b"<svg") or low.startswith(b"<!doctype") or low.startswith(b"<html") or low.startswith(b"<?xml"):
        return None
    if head.startswith(b"\x89PNG\r\n\x1a\n") and ext == ".png":
        return "image"
    if head.startswith(b"\xff\xd8\xff") and ext in (".jpg", ".jpeg"):
        return "image"
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP" and ext == ".webp":
        return "image"
    if len(head) >= 12 and head[4:8] == b"ftyp" and ext in (".mp4", ".mov"):
        return "video"
    if head.startswith(b"\x1a\x45\xdf\xa3") and ext in (".webm", ".mkv"):
        return "video"
    return None


def build_assets_router() -> APIRouter:
    api = APIRouter(prefix="/api", tags=["assets"])

    @api.post("/upload", response_model=AssetRecord, dependencies=[Depends(verify_session_token)])
    async def upload_media(request: Request, file: UploadFile = File(...)) -> AssetRecord:
        settings = request.app.state.settings
        orig_name = Path(file.filename or "upload.bin").name
        ext = Path(orig_name).suffix.lower()
        if ext not in (_ALLOWED_IMAGE_EXT | _ALLOWED_VIDEO_EXT):
            raise HTTPException(
                status_code=400,
                detail={"code": "UNSUPPORTED_TYPE", "message": f"Unsupported file extension: {ext}"},
            )

        max_bytes = settings.max_image_upload_bytes if ext in _ALLOWED_IMAGE_EXT else settings.max_video_upload_bytes
        out_name = f"up_{uuid.uuid4().hex[:12]}{ext}"
        dest = settings.uploads_dir / out_name
        tmp = dest.with_name(f".{out_name}.{uuid.uuid4().hex[:6]}.tmp")
        settings.uploads_dir.mkdir(parents=True, exist_ok=True)

        total = 0
        kind: str | None = None
        head_buf = b""
        try:
            with open(tmp, "wb") as fp:
                while True:
                    chunk = await file.read(1024 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        raise HTTPException(
                            status_code=413,
                            detail={"code": "FILE_TOO_LARGE", "message": f"Upload exceeds {max_bytes // (1024*1024)} MB limit."},
                        )
                    if kind is None:
                        head_buf += chunk[:128]
                        if len(head_buf) >= 12:
                            kind = _detect_media_kind(head_buf, ext)
                            if not kind:
                                raise HTTPException(
                                    status_code=400,
                                    detail={
                                        "code": "INVALID_MAGIC_BYTES",
                                        "message": "File header does not match allowed image/video types (SVG/HTML blocked).",
                                    },
                                )
                    fp.write(chunk)

            if total < 12 or kind is None:
                raise HTTPException(status_code=400, detail={"code": "EMPTY_FILE", "message": "Uploaded file is empty or invalid."})

            if kind == "image":
                Image.MAX_IMAGE_PIXELS = settings.max_image_pixels
                try:
                    with Image.open(tmp) as img:
                        _ = img.size
                except Exception as exc:
                    raise HTTPException(
                        status_code=400,
                        detail={"code": "BAD_IMAGE", "message": f"Invalid or oversized image: {exc}"},
                    )

            os.replace(tmp, dest)
        finally:
            if tmp.exists():
                tmp.unlink(missing_ok=True)

        now = utc_now_iso()
        request.app.state.store.save_output_meta(
            dest,
            {"original_name": orig_name, "created_at": now, "kind": kind},
        )
        return AssetRecord(
            asset_id=f"upload:{out_name}",
            filename=out_name,
            kind=kind,  # type: ignore[arg-type]
            source="upload",
            url=f"/api/assets/upload/{out_name}",
            size_bytes=total,
            created_at=now,
            meta={"original_name": orig_name},
        )

    @api.get("/assets", response_model=list[AssetRecord])
    async def list_assets(request: Request, source: str | None = None) -> list[AssetRecord]:
        return request.app.state.store.list_assets(source=source)

    @api.get("/assets/{source}/{filename}")
    async def serve_asset(source: str, filename: str, request: Request) -> FileResponse:
        try:
            target = request.app.state.store.resolve_asset_path(source, filename)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail={"code": "PATH_BLOCKED", "message": str(exc)})
        if not target.exists() or not target.is_file() or filename.startswith("."):
            raise HTTPException(status_code=404, detail={"code": "ASSET_NOT_FOUND", "message": "Asset not found."})
        return FileResponse(target, headers={"X-Content-Type-Options": "nosniff"})

    @api.delete("/assets/{source}/{filename}", dependencies=[Depends(verify_session_token)])
    async def delete_asset(source: str, filename: str, request: Request) -> dict[str, bool]:
        try:
            target = request.app.state.store.resolve_asset_path(source, filename)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail={"code": "PATH_BLOCKED", "message": str(exc)})
        if not target.exists() or not target.is_file() or filename.startswith("."):
            raise HTTPException(status_code=404, detail={"code": "ASSET_NOT_FOUND", "message": "Asset not found."})
        target.unlink(missing_ok=True)
        meta_path = target.with_suffix(target.suffix + ".meta.json")
        meta_path.unlink(missing_ok=True)
        return {"deleted": True}

    return api
