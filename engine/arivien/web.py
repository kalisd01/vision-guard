"""Local web dashboard and JSON API (served on the box's LAN address)."""

from __future__ import annotations

import threading
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse


def create_app(engine, tower, store, frigate_ui_url: str | None, site: str) -> FastAPI:
    app = FastAPI(title="Arivien Vision", docs_url="/api/docs")
    page = (Path(__file__).parent / "dashboard.html").read_text()
    page = page.replace("{{SITE}}", site).replace("{{FRIGATE_URL}}", frigate_ui_url or "")

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return page

    @app.get("/healthz")
    def health() -> dict:
        return {"ok": True}

    @app.get("/api/status")
    def status() -> dict:
        data = engine.status()
        data["tower"] = tower.state()
        return data

    @app.get("/api/alerts")
    def alerts(limit: int = 100, since: float | None = None) -> list[dict]:
        return store.recent(limit=min(limit, 1000), since=since)

    @app.post("/api/alerts/{alert_id}/ack")
    def ack(alert_id: int) -> dict:
        if engine.acknowledge(alert_id) == 0:
            raise HTTPException(404, "no active, unacknowledged alert with that id")
        return {"acknowledged": 1}

    @app.post("/api/ack")
    def ack_all() -> dict:
        return {"acknowledged": engine.acknowledge(None)}

    @app.post("/api/tower/test")
    def tower_test() -> dict:
        threading.Thread(target=tower.test, daemon=True).start()
        return {"testing": True}

    return app
