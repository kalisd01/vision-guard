"""Local web dashboard and JSON API (served on the box's LAN address)."""

from __future__ import annotations

import csv
import datetime as dt
import html
import io
import logging
import secrets
import threading
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, Response
from fastapi.security import HTTPBasic, HTTPBasicCredentials

log = logging.getLogger(__name__)

# Header every state-changing request must carry. Browsers will not let
# another website add a custom header to a cross-site request without a CORS
# preflight, which this server never approves, so a malicious page open on a
# shop PC cannot silence alarms or click the relays.
ACTION_HEADER = "X-Arivien-Action"


CSV_HEADER = ["id", "started", "ended", "duration_seconds", "acknowledged", "rule_id", "rule",
              "type", "severity", "camera", "message"]


def _cell(value) -> str:
    """Make a value safe for a spreadsheet: text starting with = + - @ would
    run as a formula in Excel, and a classification state or rule name in an
    alert message must never do that."""
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def _when(ts: float | None, tz) -> str:
    return "" if ts is None else dt.datetime.fromtimestamp(ts, tz).isoformat(timespec="seconds")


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
    if not password:
        log.warning("the dashboard has NO password: anyone on this network can open it, silence alarms "
                    "and download the alert log. Set DASHBOARD_PASSWORD in .env (scripts/setup.sh makes one).")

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
        data["login"] = bool(password)
        outbox = next((s for s in getattr(engine, "sinks", []) if hasattr(s, "waiting")), None)
        data["notify_waiting"] = outbox.waiting() if outbox is not None else 0
        data["tower"] = tower.state()
        if hasattr(tower, "states"):
            data["towers"] = tower.states()
        return data

    @app.get("/api/alerts", dependencies=[Depends(login)])
    def alerts(limit: int = Query(100, ge=1, le=1000), since: float | None = None) -> list[dict]:
        return store.recent(limit=limit, since=since)

    @app.get("/api/alerts.csv", dependencies=[Depends(login)])
    def alerts_csv(since: float | None = None, until: float | None = None) -> Response:
        """Audit trail: every alert with start, end, duration and acknowledgement."""
        tz = getattr(engine, "tz", None)
        buf = io.StringIO()
        out = csv.writer(buf)
        out.writerow(CSV_HEADER)
        for a in store.export(since=since, until=until):
            duration = "" if a["ended_at"] is None else round(a["ended_at"] - a["started_at"])
            out.writerow([
                a["id"], _when(a["started_at"], tz), _when(a["ended_at"], tz), duration,
                _when(a["acked_at"], tz), *[_cell(a[k]) for k in
                ("rule_id", "rule_name", "rule_type", "severity", "camera", "message")],
            ])
        stamp = dt.datetime.now(tz).strftime("%Y%m%d-%H%M")
        return Response(
            buf.getvalue().encode("utf-8-sig"),  # BOM: Excel opens Indian scripts correctly
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="arivien-alerts-{stamp}.csv"'},
        )

    @app.post("/api/alerts/{alert_id}/ack", dependencies=[Depends(login), Depends(action)])
    def ack(alert_id: int) -> dict:
        if engine.acknowledge(alert_id) == 0:
            raise HTTPException(404, "no active, unacknowledged alert with that id")
        return {"acknowledged": 1}

    @app.post("/api/ack", dependencies=[Depends(login), Depends(action)])
    def ack_all() -> dict:
        return {"acknowledged": engine.acknowledge(None)}

    @app.post("/api/tower/test", dependencies=[Depends(login), Depends(action)])
    def tower_test(name: str | None = None) -> dict:
        towers = getattr(tower, "towers", {"default": tower})
        if name is not None and name not in towers:
            raise HTTPException(404, f"no tower called {name!r}")
        if name is None or not hasattr(tower, "towers"):
            threading.Thread(target=tower.test, daemon=True).start()
        else:
            threading.Thread(target=tower.test, args=(name,), daemon=True).start()
        return {"testing": name or "all"}

    return app
