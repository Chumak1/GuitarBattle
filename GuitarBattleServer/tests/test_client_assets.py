"""Public client asset manifest and bundle endpoints.

These tests do not need the database: the router only serves two generated
files from ``settings.client_assets_dir``.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from app.config import settings

PREFIX = "/api/v1/client-assets"
BUNDLE_BYTES = b"PK\x03\x04fake-guitarbattle-bundle"


def _manifest_payload(bundle: bytes) -> dict[str, object]:
    archive_sha = hashlib.sha256(bundle).hexdigest()
    sample = b"fake-wav"
    return {
        "schema": 1,
        "version": archive_sha,
        "archive_url": f"{PREFIX}/bundle.zip",
        "archive_size_bytes": len(bundle),
        "archive_sha256": archive_sha,
        "files": [
            {
                "path": "metronome/wooden-metronome-click.wav",
                "size_bytes": len(sample),
                "sha256": hashlib.sha256(sample).hexdigest(),
            }
        ],
    }


@pytest.fixture()
def assets_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(settings, "client_assets_dir", tmp_path)
    return tmp_path


def _write_assets(directory: Path) -> dict[str, object]:
    manifest = _manifest_payload(BUNDLE_BYTES)
    (directory / "bundle.zip").write_bytes(BUNDLE_BYTES)
    (directory / "manifest.json").write_text(
        json.dumps(manifest), encoding="utf-8"
    )
    return manifest


def test_manifest_is_served(client, assets_dir: Path):
    manifest = _write_assets(assets_dir)

    response = client.get(f"{PREFIX}/manifest")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    assert response.headers["cache-control"] == "no-cache"
    assert response.json() == manifest


def test_manifest_has_expected_contract_fields(client, assets_dir: Path):
    _write_assets(assets_dir)

    body = client.get(f"{PREFIX}/manifest").json()

    assert set(body) == {
        "schema",
        "version",
        "archive_url",
        "archive_size_bytes",
        "archive_sha256",
        "files",
    }
    assert body["schema"] == 1
    assert body["version"] == body["archive_sha256"]
    assert body["archive_url"] == f"{PREFIX}/bundle.zip"
    assert body["archive_size_bytes"] == len(BUNDLE_BYTES)
    assert len(body["version"]) == 64
    assert body["version"] == body["version"].lower()
    assert body["files"] == [
        {
            "path": "metronome/wooden-metronome-click.wav",
            "size_bytes": body["files"][0]["size_bytes"],
            "sha256": body["files"][0]["sha256"],
        }
    ]
    assert set(body["files"][0]) == {"path", "size_bytes", "sha256"}


def test_bundle_is_served_as_zip_download(client, assets_dir: Path):
    _write_assets(assets_dir)

    response = client.get(f"{PREFIX}/bundle.zip")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/zip")
    assert response.headers["cache-control"] == "no-cache"
    assert 'filename="guitarbattle-sounds.zip"' in response.headers["content-disposition"]
    assert response.content == BUNDLE_BYTES


def test_bundle_head_reports_size_without_body(client, assets_dir: Path):
    _write_assets(assets_dir)

    response = client.head(f"{PREFIX}/bundle.zip")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/zip")
    assert int(response.headers["content-length"]) == len(BUNDLE_BYTES)
    assert response.content == b""


def test_manifest_returns_503_when_missing(client, assets_dir: Path):
    response = client.get(f"{PREFIX}/manifest")

    assert response.status_code == 503
    assert response.json()["detail"] == "Client asset manifest is not available"


def test_bundle_returns_503_when_missing(client, assets_dir: Path):
    (assets_dir / "manifest.json").write_text("{}", encoding="utf-8")

    response = client.get(f"{PREFIX}/bundle.zip")

    assert response.status_code == 503
    assert response.json()["detail"] == "Client asset bundle is not available"


def test_manifest_returns_503_when_bundle_is_missing(client, assets_dir: Path):
    manifest = _manifest_payload(BUNDLE_BYTES)
    (assets_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    response = client.get(f"{PREFIX}/manifest")

    assert response.status_code == 503
    assert response.json()["detail"] == "Client asset bundle is not available"


def test_asset_path_cannot_escape_assets_dir(assets_dir: Path):
    """Filenames are fixed, but the containment guard must still reject escape."""
    from fastapi import HTTPException

    from app.api.v1.client_assets import _asset_path

    with pytest.raises(HTTPException) as excinfo:
        _asset_path("../outside.txt")

    assert excinfo.value.status_code == 503


# ---------------------------------------------------------------------------
# Per-file endpoint (browser guitar sampler)
# ---------------------------------------------------------------------------
import io
import zipfile


def _zip_bytes(members: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return buffer.getvalue()


SFZ_TEXT = b"""<group>
loop_mode=loop_continuous
<region>
lokey=62 hikey=65
pitch_keycenter=64
sample=samples/C2.flac
"""
FLAC_BYTES = b"fLaC\x00\x00\x00\x22fake-flac"
WAV_BYTES = b"RIFF....WAVEfmt "


def _write_sampler_assets(directory: Path) -> dict:
    """Manifest + bundle holding the editor sampler fixtures."""
    members = {
        "guitar/bank small.sfz": SFZ_TEXT,
        "guitar/samples/C2.flac": FLAC_BYTES,
        "metronome/click.wav": WAV_BYTES,
        "guitar/LICENSE.txt": b"license",
    }
    bundle = _zip_bytes(members)
    manifest = _manifest_payload(bundle)
    manifest["files"] = [
        {
            "path": name,
            "size_bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        }
        for name, data in members.items()
    ]
    (directory / "bundle.zip").write_bytes(bundle)
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return manifest


def test_asset_file_streams_a_bundle_member(client, assets_dir: Path):
    _write_sampler_assets(assets_dir)

    response = client.get(
        f"{PREFIX}/file", params={"path": "guitar/bank small.sfz"}
    )

    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/plain")
    assert response.headers["cache-control"] == "public, max-age=3600"
    assert int(response.headers["content-length"]) == len(SFZ_TEXT)
    assert response.content == SFZ_TEXT


def test_asset_file_uses_the_right_audio_types(client, assets_dir: Path):
    _write_sampler_assets(assets_dir)

    flac = client.get(f"{PREFIX}/file", params={"path": "guitar/samples/C2.flac"})
    wav = client.get(f"{PREFIX}/file", params={"path": "metronome/click.wav"})

    assert flac.status_code == 200
    assert flac.headers["content-type"] == "audio/flac"
    assert flac.content == FLAC_BYTES
    assert wav.headers["content-type"] == "audio/wav"


def test_asset_file_prefers_an_extracted_file(client, assets_dir: Path):
    _write_sampler_assets(assets_dir)
    extracted = assets_dir / "guitar" / "bank small.sfz"
    extracted.parent.mkdir(parents=True)
    extracted.write_bytes(b"<region> extracted")

    response = client.get(
        f"{PREFIX}/file", params={"path": "guitar/bank small.sfz"}
    )

    assert response.status_code == 200
    assert response.content == b"<region> extracted"


@pytest.mark.parametrize(
    "bad_path",
    [
        "../outside.txt",
        "/etc/passwd",
        "guitar/../../outside.txt",
        "guitar//samples/C2.flac",
        "./guitar/samples/C2.flac",
        "guitar\\..\\..\\outside.txt",
        "",
    ],
)
def test_asset_file_rejects_traversal(client, assets_dir: Path, bad_path):
    _write_sampler_assets(assets_dir)

    response = client.get(f"{PREFIX}/file", params={"path": bad_path})

    assert response.status_code in (400, 422), response.text


def test_asset_file_rejects_unlisted_and_missing_members(client, assets_dir: Path):
    _write_sampler_assets(assets_dir)
    # Present in the archive but not in the manifest.
    (assets_dir / "secret.txt").write_text("hidden", encoding="utf-8")

    unlisted = client.get(f"{PREFIX}/file", params={"path": "secret.txt"})
    missing = client.get(
        f"{PREFIX}/file", params={"path": "guitar/samples/missing.flac"}
    )
    directory = client.get(f"{PREFIX}/file", params={"path": "guitar"})

    assert unlisted.status_code == 404
    assert missing.status_code == 404
    assert directory.status_code == 404


def test_asset_file_requires_a_manifest(client, assets_dir: Path):
    response = client.get(
        f"{PREFIX}/file", params={"path": "guitar/samples/C2.flac"}
    )

    assert response.status_code == 503
    assert response.json()["detail"] == "Client asset manifest is not available"


def test_asset_file_requires_the_bundle(client, assets_dir: Path):
    manifest = _manifest_payload(BUNDLE_BYTES)
    manifest["files"] = [
        {"path": "guitar/samples/C2.flac", "size_bytes": 4, "sha256": "0" * 64}
    ]
    (assets_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    response = client.get(
        f"{PREFIX}/file", params={"path": "guitar/samples/C2.flac"}
    )

    assert response.status_code == 503


def test_admin_scripts_have_no_external_sources():
    """CSP is script-src 'self': every admin script must be first-party."""
    import re

    root = Path(__file__).resolve().parents[1] / "app" / "static" / "admin"
    html = (root / "index.html").read_text(encoding="utf-8")
    sources = re.findall(r"<script[^>]+src=\"([^\"]+)\"", html)
    assert sources
    for source in sources:
        assert not source.startswith("http://") and not source.startswith("https://"), source
        assert source.startswith("./") or source.startswith("/"), source
    editor = (root / "admin-tab-editor.js").read_text(encoding="utf-8")
    assert "cdn" not in editor.lower()
    assert "https://" not in editor
