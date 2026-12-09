"""Exercise the built shell contract through the production FastAPI mount."""

from pathlib import Path
from shutil import copytree

from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from roleradar.api.app import create_app
from roleradar.deployment import private_deployment
from roleradar.release import release_id

FRONTEND = Path(__file__).resolve().parents[1] / "frontend"
AUTHORITY = "synthetic.demo.ts.net"
LOGIN = "owner@example.test"


def test_private_pwa_metadata_and_assets(tmp_path: Path) -> None:
    static = copytree(FRONTEND / "public", tmp_path / "dist")
    (static / "index.html").write_bytes((FRONTEND / "index.html").read_bytes())
    (static / "assets").mkdir()
    (static / "assets" / "index-123456ab.js").write_text("/* synthetic build */")
    deployment = private_deployment("tailscale-serve", f"https://{AUTHORITY}", LOGIN)
    app = create_app(sessionmaker(), {}, static_dir=static, deployment=deployment)
    client = TestClient(app, base_url=f"https://{AUTHORITY}", client=("127.0.0.1", 12345))
    auth = {"Tailscale-User-Login": LOGIN}

    assert client.get("/").status_code == 403
    for path in ("/", "/index.html"):
        shell = client.get(path, headers=auth)
        assert shell.status_code == 200
        assert "no-store" in shell.headers["cache-control"]
        assert 'name="roleradar-deployment" content="tailscale-serve"' in shell.text
        assert f'name="roleradar-release" content="{release_id(app.version, static)}"' in shell.text
        assert LOGIN not in shell.text and AUTHORITY not in shell.text

    manifest = client.get("/manifest.webmanifest", headers=auth)
    assert manifest.status_code == 200
    assert manifest.headers["content-type"] == "application/manifest+json"
    assert "no-store" in manifest.headers["cache-control"]
    metadata = manifest.json()
    assert metadata["id"] == metadata["start_url"] == metadata["scope"] == "/"
    assert metadata["name"] == metadata["short_name"] == "RoleRadar"
    assert metadata["display"] == "standalone"

    for path, size in (
        ("/apple-touch-icon.png", 180),
        ("/icon-192.png", 192),
        ("/icon-512.png", 512),
    ):
        icon = client.get(path, headers=auth)
        assert icon.status_code == 200 and icon.headers["content-type"] == "image/png"
        assert "no-store" in icon.headers["cache-control"]
        assert icon.content.startswith(b"\x89PNG\r\n\x1a\n")
        assert int.from_bytes(icon.content[16:20], "big") == size
        assert int.from_bytes(icon.content[20:24], "big") == size
        assert icon.content[25] == 2  # RGB PNG with no alpha channel

    asset = client.get("/assets/index-123456ab.js", headers=auth)
    assert asset.status_code == 200 and "no-store" not in asset.headers.get("cache-control", "")
    missing = client.get("/assets/old-87654321.js", headers=auth)
    assert missing.status_code == 404 and "no-store" in missing.headers["cache-control"]
