from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

FRONTEND_DIST = Path(__file__).resolve().parents[2] / "web" / "build-workbench" / "dist"
RESERVED_WORKBENCH_PATHS = {"api", "assets"}
RESERVED_PLATFORM_PATHS = {"api", "assets"}

router = APIRouter(tags=["home"])

_MINIMAL_FRONTEND_SHELL = """<!doctype html>
<html lang="en">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0" />
    <meta
      name="description"
      content="Build Workbench public home for TRPG world authoring, review, sealing, and artifact downloads."
    />
    <link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 64'%3E%3Crect width='64' height='64' rx='8' fill='%23f4efe3'/%3E%3Cpath d='M16 15h32v34H16z' fill='%23fffaf0' stroke='%23362f2a' stroke-width='4'/%3E%3Cpath d='M23 24h18M23 32h18M23 40h12' stroke='%23a23b2a' stroke-width='4' stroke-linecap='round'/%3E%3C/svg%3E" />
    <title>Build Workbench</title>
  </head>
  <body>
    <div id="root"></div>
  </body>
</html>
"""


def mount_frontend_assets(app: FastAPI) -> None:
    assets_dir = FRONTEND_DIST / "assets"
    if assets_dir.exists():
        app.mount(
            "/build-workbench/assets",
            StaticFiles(directory=assets_dir),
            name="build-workbench-assets",
        )


def _frontend_shell():
    index_html = FRONTEND_DIST / "index.html"
    if index_html.exists():
        return FileResponse(index_html, media_type="text/html")
    return HTMLResponse(_MINIMAL_FRONTEND_SHELL)


@router.get("/", include_in_schema=False)
def home_page():
    return _frontend_shell()


@router.get("/workbench", include_in_schema=False)
def workbench_shortcut_shell():
    raise HTTPException(status_code=404, detail="not found")


@router.get("/build-workbench/{stage_session_id}", include_in_schema=False)
def workbench_shell(stage_session_id: str):
    if stage_session_id in RESERVED_WORKBENCH_PATHS:
        raise HTTPException(status_code=404, detail="not found")
    return _frontend_shell()


@router.get("/platform", include_in_schema=False)
def platform_shell():
    return _frontend_shell()


@router.get("/platform/{path:path}", include_in_schema=False)
def platform_nested_shell(path: str):
    first_segment = path.split("/", 1)[0]
    if first_segment in RESERVED_PLATFORM_PATHS:
        raise HTTPException(status_code=404, detail="not found")
    return _frontend_shell()
