from __future__ import annotations

import asyncio
import tempfile
from starlette.responses import StreamingResponse
from datetime import date, datetime
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response

from apps.api.dependencies import get_db_pool, require_role
from common.audit import AuditLog
from common.errors import NotFoundError
from common.security import TokenPayload
from services.ingestion_service.file_upload_repository import FileUploadRepository

from apps.api.routers.v1.upload_bulk import bounds, manifest, select_metadata, build_archive, check_disk, SPOOL

_bulk_slots = asyncio.Semaphore(1)

router = APIRouter(prefix="/api/v1/uploads", tags=["uploads"])


def _iso(value):
    return value.isoformat() if value else None


@router.get("")
async def list_uploads(
    request: Request,
    user: TokenPayload = Depends(require_role("viewer")),
    site_id: str | None = Query(default=None),
    device_id: str | None = Query(default=None),
    data_type: str | None = Query(default=None),
    communication_mode: str | None = Query(default=None),
    processing_status: str | None = Query(default=None),
    file_name: str | None = Query(default=None),
    from_time: datetime | None = Query(default=None, alias="from"),
    to_time: datetime | None = Query(default=None, alias="to"),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> dict:
    pool = get_db_pool(request)
    total, rows = await FileUploadRepository(pool).list_uploads(
        site_id=site_id,
        device_id=device_id,
        data_type=data_type,
        communication_mode=communication_mode,
        processing_status=processing_status,
        file_name_query=file_name,
        from_time=from_time,
        to_time=to_time,
        limit=limit,
        offset=offset,
    )
    return {
        "ok": True,
        "total": total,
        "limit": limit,
        "offset": offset,
        "uploads": [
            {
                "file_name": row["file_name"],
                "device_id": row["device_id"],
                "site_id": row["site_id"],
                "data_type": row["data_type"],
                "communication_mode": row["communication_mode"],
                "upload_origin": row["upload_origin"],
                "record_count": row["record_count"],
                "received_at": _iso(row["received_at"]),
                "processing_status": row["processing_status"],
                "processing_attempts": row["processing_attempts"],
                "processing_started_at": _iso(row["processing_started_at"]),
                "processed_at": _iso(row["processed_at"]),
                "failed_at": _iso(row["failed_at"]),
                "last_error": row["last_error"],
                "original_available": bool(row["original_available"]),
                "sha256": row["sha256"],
                "byte_length": row["byte_length"],
                "content_type": row["content_type"],
                "stored_at": _iso(row["stored_at"]),
            }
            for row in rows
        ],
    }


@router.get("/bulk/devices")
async def bulk_devices(request: Request, user: TokenPayload = Depends(require_role("operator"))):
    async with get_db_pool(request).acquire() as conn:
        rows = await conn.fetch("SELECT DISTINCT device_id FROM file_uploads ORDER BY device_id")
    return {"devices": [r["device_id"] for r in rows if r["device_id"]]}


@router.get("/bulk/preview")
async def bulk_preview(request: Request, start: date, end: date,
                       device_id: str | None = Query(default=None, max_length=128),
                       user: TokenPayload = Depends(require_role("operator"))):
    try:
        lo, hi = bounds(start, end)
        async with get_db_pool(request).acquire() as conn:
            entries, size, token = manifest(await select_metadata(conn, lo, hi, device_id))
        check_disk(size)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"archive_bytes": size, "selection": token}


class _ArchiveResponse(StreamingResponse):
    def __init__(self, out, size, start, end):
        self.out = out
        async def chunks():
            while True:
                chunk = out.read(256*1024)
                if not chunk:
                    break
                yield chunk
        super().__init__(chunks(), media_type="application/zip", headers={
            "Content-Disposition": f'attachment; filename="MAGRIS_{start}_{end}.zip"',
            "Content-Length": str(size), "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff", "X-Accel-Buffering": "no"})

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            try:
                self.out.close()
            finally:
                _bulk_slots.release()


@router.get("/bulk/archive")
async def bulk_archive(request: Request, start: date, end: date,
                       selection: str = Query(min_length=64, max_length=64),
                       device_id: str | None = Query(default=None, max_length=128),
                       user: TokenPayload = Depends(require_role("operator"))):
    if _bulk_slots.locked():
        raise HTTPException(429, "Export busy; retry shortly.")
    await _bulk_slots.acquire()
    out = None
    handed_off = False
    try:
        pool = get_db_pool(request)
        lo, hi = bounds(start, end)
        async with pool.acquire() as conn:
            async with conn.transaction(isolation="repeatable_read", readonly=True):
                entries, size, token = manifest(await select_metadata(conn, lo, hi, device_id))
                if selection != token:
                    raise HTTPException(409, "Upload selection changed; preview again.")
                check_disk(size)
                out = tempfile.TemporaryFile(mode="w+b", dir=SPOOL)
                await build_archive(conn, entries, size, out)
        # One audit event per archive; first selected real file is the FK-like
        # anchor, NOT the archive fingerprint. Full scope is explicit in metadata.
        await AuditLog(pool).record(actor_user_id=user.sub, action="upload.download_bulk",
            target_type="file_upload", target_id=entries[0][0],
            new_value={"scope": "bulk_archive", "anchor_file": entries[0][0],
                       "selection": token, "device_id": device_id, "start": str(start),
                       "end": str(end), "file_count": len(entries), "archive_bytes": size})
        response = _ArchiveResponse(out, size, start, end)
        handed_off = True
        return response
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    finally:
        if not handed_off:
            try:
                if out is not None:
                    out.close()
            finally:
                _bulk_slots.release()


@router.get("/{file_name}/download")
async def download_original_upload(
    file_name: str,
    request: Request,
    user: TokenPayload = Depends(require_role("operator")),
) -> Response:
    pool = get_db_pool(request)
    row = await FileUploadRepository(pool).get_original_payload(file_name)
    if row is None:
        raise NotFoundError("retained original upload", file_name)

    await AuditLog(pool).record(
        actor_user_id=user.sub,
        action="upload.download_original",
        target_type="file_upload",
        target_id=file_name,
        new_value={"sha256": row["sha256"], "byte_length": row["byte_length"]},
    )
    encoded_name = quote(file_name, safe="")
    return Response(
        content=bytes(row["payload"]),
        media_type="text/csv",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{encoded_name}",
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "X-Content-SHA256": row["sha256"],
            "X-Content-Bytes": str(row["byte_length"]),
        },
    )
