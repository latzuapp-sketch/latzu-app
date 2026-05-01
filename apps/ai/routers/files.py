"""File text extraction endpoint.

POST /api/files/extract   — accepts multipart file upload
                            returns { text, chars, truncated }
Supported types: .txt, .md, .csv, .pdf
"""

import io
import logging

from fastapi import APIRouter, Depends, HTTPException, UploadFile
from fastapi.responses import JSONResponse

from core.auth import CurrentUser, get_current_user

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/files", tags=["files"])

_ALLOWED = {"txt", "md", "csv", "pdf"}
_MAX_CHARS = 15_000
_MAX_BYTES = 10 * 1024 * 1024  # 10 MB


@router.post("/extract")
async def extract_file(
    file: UploadFile,
    _: CurrentUser = Depends(get_current_user),
) -> JSONResponse:
    ext = (file.filename or "").rsplit(".", 1)[-1].lower()
    if ext not in _ALLOWED:
        raise HTTPException(status_code=400, detail=f"Tipo .{ext} no soportado. Usa PDF, TXT, MD o CSV.")

    raw = await file.read()
    if len(raw) > _MAX_BYTES:
        raise HTTPException(status_code=413, detail="El archivo supera los 10 MB.")

    text = ""
    if ext in {"txt", "md", "csv"}:
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("latin-1", errors="replace")

    elif ext == "pdf":
        try:
            from pypdf import PdfReader  # type: ignore[import-untyped]

            reader = PdfReader(io.BytesIO(raw))
            parts = []
            for page in reader.pages:
                extracted = page.extract_text() or ""
                parts.append(extracted)
            text = "\n".join(parts)
        except Exception as exc:
            logger.warning("PDF extraction failed: %s", exc)
            raise HTTPException(status_code=422, detail="No se pudo extraer texto del PDF.")

    text = text.strip()
    if len(text) < 20:
        raise HTTPException(status_code=422, detail="El archivo no contiene texto suficiente.")

    truncated = len(text) > _MAX_CHARS
    return JSONResponse(
        content={
            "text": text[:_MAX_CHARS],
            "chars": len(text),
            "truncated": truncated,
        }
    )
