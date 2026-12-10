"""Public client asset bundle and manifest.

The desktop client downloads its metronome clicks and MIDI sample banks from
these endpoints instead of reading the local ``Sounds`` tree. The files are
generated offline by ``scripts/build_client_assets.py`` and mounted into the
API container, so this module only serves them: no database access and no
user-controlled path segments beyond the manifest-listed files.

All endpoints are public. The manifest ``version`` is the SHA-256 of the
archive, which lets the client skip the download when its cached copy matches.

Individual files
----------------
``GET /client-assets/file?path=...`` serves one asset for the browser guitar
sampler in the admin tab editor. The production volume only contains
``manifest.json`` and ``bundle.zip``, so a file that is not extracted on disk
is streamed straight out of the archive. In both cases the path must be listed
in the manifest: the endpoint can never read another file from the volume, a
``.env`` or anything outside the asset root.
"""

from __future__ import annotations

import json
import zipfile
from collections.abc import Iterator
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query, status
from fastapi.responses import FileResponse, StreamingResponse

from app.config import settings

router = APIRouter(prefix="/client-assets", tags=["client-assets"])

MANIFEST_FILENAME = "manifest.json"
BUNDLE_FILENAME = "bundle.zip"
BUNDLE_DOWNLOAD_NAME = "guitarbattle-sounds.zip"

# The client compares the manifest version with a cached value on every launch,
# so intermediaries must not serve a stale manifest after a deployment.
NO_CACHE_HEADERS = {"Cache-Control": "no-cache"}
# Individual samples are versioned by the manifest; an hour of browser caching
# keeps one editing session from re-downloading the same samples.
ASSET_CACHE_HEADERS = {"Cache-Control": "public, max-age=3600"}

#: Content type per extension. The guitar sampler only needs ``.sfz`` and
#: ``.flac``; the rest are listed so a browser can display the bank's text and
#: picture if they are opened directly. Unknown extensions stay binary.
CONTENT_TYPES = {
    ".sfz": "text/plain; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".json": "application/json",
    ".flac": "audio/flac",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".mp3": "audio/mpeg",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
}
DEFAULT_CONTENT_TYPE = "application/octet-stream"

_UNAVAILABLE = status.HTTP_503_SERVICE_UNAVAILABLE
_CHUNK_BYTES = 256 * 1024


def _asset_path(filename: str) -> Path:
    """Resolve a generated asset inside ``settings.client_assets_dir``.

    Filenames are constants defined in this module, but the containment check
    keeps a misconfigured or symlinked directory from exposing other files.
    """
    root = settings.client_assets_dir.resolve()
    path = (root / filename).resolve()
    if not path.is_relative_to(root):
        raise HTTPException(status_code=_UNAVAILABLE, detail="Client assets are not available")
    return path


def _require_asset(filename: str, detail: str) -> Path:
    path = _asset_path(filename)
    if not path.is_file():
        raise HTTPException(status_code=_UNAVAILABLE, detail=detail)
    return path


@router.get("/manifest", summary="Get the client asset manifest")
def get_client_assets_manifest() -> FileResponse:
    """Return the generated manifest.

    A manifest without its archive is unusable, so report 503 while either file
    is missing (for example during a partial deployment) instead of letting the
    client fail halfway through the download.
    """
    manifest = _require_asset(MANIFEST_FILENAME, "Client asset manifest is not available")
    _require_asset(BUNDLE_FILENAME, "Client asset bundle is not available")
    return FileResponse(
        path=manifest,
        media_type="application/json",
        headers=NO_CACHE_HEADERS,
    )


@router.get("/bundle.zip", summary="Download the client asset bundle")
def download_client_assets_bundle() -> FileResponse:
    """Return the generated zip archive as a download."""
    bundle = _require_asset(BUNDLE_FILENAME, "Client asset bundle is not available")
    return FileResponse(
        path=bundle,
        media_type="application/zip",
        filename=BUNDLE_DOWNLOAD_NAME,
        headers=NO_CACHE_HEADERS,
    )


def _normalise_asset_name(raw: str) -> str:
    """Validate a manifest-relative path (``guitar/samples/...``).

    Rejects absolute paths, backslashes, NUL bytes, empty segments and any
    ``.``/``..`` segment. The manifest membership check that follows is the
    real guard against reading an arbitrary file; this only keeps obviously
    hostile input out before any path is built.
    """
    candidate = (raw or "").strip().replace("\\", "/")
    if not candidate or candidate.startswith("/") or "\x00" in candidate:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Asset path must be a relative manifest path",
        )

    parts = candidate.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Asset path must not contain empty, '.' or '..' segments",
        )
    return candidate


def _manifest_files() -> dict[str, dict]:
    """Path -> manifest entry for every published file.

    A missing or broken manifest answers 503: the same reason the manifest
    endpoint does, because without it no path can be proven to be public.
    """
    manifest_path = _require_asset(
        MANIFEST_FILENAME, "Client asset manifest is not available"
    )
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(
            status_code=_UNAVAILABLE, detail="Client asset manifest is not readable"
        ) from exc

    files = payload.get("files") if isinstance(payload, dict) else None
    if not isinstance(files, list):
        raise HTTPException(
            status_code=_UNAVAILABLE, detail="Client asset manifest is not readable"
        )

    result: dict[str, dict] = {}
    for entry in files:
        if not isinstance(entry, dict):
            continue
        name = entry.get("path")
        if isinstance(name, str) and name:
            result[name] = entry
    return result


def _content_type(name: str) -> str:
    return CONTENT_TYPES.get(Path(name).suffix.lower(), DEFAULT_CONTENT_TYPE)


def _stream_bundle_member(bundle: Path, member: str) -> Iterator[bytes]:
    with zipfile.ZipFile(bundle) as archive:
        with archive.open(member) as handle:
            while True:
                chunk = handle.read(_CHUNK_BYTES)
                if not chunk:
                    break
                yield chunk


@router.get(
    "/file",
    summary="Read one file from the client asset bundle",
    response_model=None,
)
def get_client_asset_file(
    path: str = Query(
        ...,
        min_length=1,
        max_length=512,
        description="Manifest path, for example guitar/samples/bridge/small/C2_s1_01.flac",
    ),
):
    """Serve one manifest-listed client asset.

    * an extracted file under ``client_assets_dir`` is served with
      :class:`FileResponse`;
    * otherwise the member is streamed from ``bundle.zip`` (the production
      volume only keeps the archive);
    * a path that is not in the manifest, a directory or a missing member is
      **404**; traversal/absolute paths are **400**; a missing manifest or
      bundle is **503**.

    This is what the admin editor's browser guitar sampler uses to load the
    same FreePats SFZ bank the desktop client plays.
    """
    name = _normalise_asset_name(path)

    if name not in _manifest_files():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Client asset not found"
        )

    root = settings.client_assets_dir.resolve()
    try:
        disk_path = (root / name).resolve()
    except (OSError, ValueError):  # pragma: no cover - defensive
        disk_path = None

    if (
        disk_path is not None
        and disk_path.is_relative_to(root)
        and disk_path.is_file()
    ):
        return FileResponse(
            path=disk_path,
            media_type=_content_type(name),
            headers=ASSET_CACHE_HEADERS,
        )

    bundle = _require_asset(BUNDLE_FILENAME, "Client asset bundle is not available")
    try:
        with zipfile.ZipFile(bundle) as archive:
            info = archive.getinfo(name)
    except KeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Client asset not found"
        ) from exc
    except (zipfile.BadZipFile, OSError) as exc:
        raise HTTPException(
            status_code=_UNAVAILABLE, detail="Client asset bundle is not readable"
        ) from exc

    if info.is_dir():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Client asset not found"
        )

    headers = {
        **ASSET_CACHE_HEADERS,
        "Content-Length": str(info.file_size),
    }
    return StreamingResponse(
        _stream_bundle_member(bundle, name),
        media_type=_content_type(name),
        headers=headers,
    )


# FastAPI does not add HEAD automatically for GET routes. Clients (and deploy
# checks) use HEAD to read the archive size before downloading.
@router.head("/manifest", include_in_schema=False)
def head_client_assets_manifest() -> FileResponse:
    return get_client_assets_manifest()


@router.head("/bundle.zip", include_in_schema=False)
def head_client_assets_bundle() -> FileResponse:
    return download_client_assets_bundle()
