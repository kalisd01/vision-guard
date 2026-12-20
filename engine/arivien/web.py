"""Local web dashboard and JSON API (served on the box's LAN address)."""

from __future__ import annotations

import html
import secrets
import threading
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials

# Header every state-changing request must carry. Browsers will not let
# another website add a custom header to a cross-site request without a CORS
# preflight, which this server never approves, so a malicious page open on a
# shop PC cannot silence alarms or click the relays.
ACTION_HEADER = "X-Arivien-Action"


def create_app(engine, tower, store, frigate_ui_url: str | None, site: str, web_cfg: dict | None = None) -> FastAPI:
    web_cfg = web_cfg or {}
    app = FastAPI(title="Arivien Vision", docs_url="/api/docs")
    page = (Path(__file__).parent / "dashboard.html").read_text()
    # Only real web addresses may become the "Cameras & zones" link.
    if frigate_ui_url and not frigate_ui_url.lower().startswith(("http://", "https://")):
        frigate_ui_url = None
    # Escape config values: they are inserted into HTML text and an attribute.
    page = page.replace("{{SITE}}", html.escape(site)).replace("{{FRIGATE_URL}}", html.escape(frigate_ui_url or ""))

    # Optional login. Without a password the dashboard is open to the LAN.
    user, password = web_cfg.get("username") or "admin", web_cfg.get("password") or ""
    basic = HTTPBasic(auto_error=False)

    def login(creds: HTTPBasicCredentials | None = Depends(basic)) -> None:
        if not password:
            return
        ok = creds is not None and secrets.compare_digest(creds.username.encode(), user.encode()) \
            and secrets.compare_digest(creds.password.encode(), password.encode())
        if not ok:
            raise HTTPException(401, "login required", headers={"WWW-Authenticate": 'Basic realm="Arivien"'})

    def action(request: Request) -> None:
        if request.headers.get(ACTION_HEADER) != "1":
            raise HTTPException(403, f"missing {ACTION_HEADER} header")

    @app.get("/", response_class=HTMLResponse, dependencies=[Depends(login)])
    def index() -> str:
        return page

    @app.get("/healthz")
    def health() -> dict:
        return {"ok": True}

    @app.get("/api/status", dependencies=[Depends(login)])
    def status() -> dict:
        data = engine.status()
        data["tower"] = tower.state()
        return data

    @app.get("/api/alerts", dependencies=[Depends(login)])
    def alerts(limit: int = Query(100, ge=1, le=1000), since: float | None = None) -> list[dict]:
        return store.recent(limit=limit, since=since)

    @app.post("/api/alerts/{alert_id}/ack", dependencies=[Depends(login), Depends(action)])
    def ack(alert_id: int) -> dict:
        if engine.acknowledge(alert_id) == 0:
            raise HTTPException(404, "no active, unacknowledged alert with that id")
        return {"acknowledged": 1}

    @app.post("/api/ack", dependencies=[Depends(login), Depends(action)])
    def ack_all() -> dict:
        return {"acknowledged": engine.acknowledge(None)}

    @app.post("/api/tower/test", dependencies=[Depends(login), Depends(action)])
    def tower_test() -> dict:
        threading.Thread(target=tower.test, daemon=True).start()
        return {"testing": True}

    return app
