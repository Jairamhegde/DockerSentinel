"""Read-only web dashboard over the incidents SQLite file.

It never talks to Kubernetes and never changes anything: it only reads the database
that `docksentinel watch` writes.
"""
from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from ..store import Store

HERE = Path(__file__).parent


def create_app(db_path: str = "docksentinel.db") -> FastAPI:
    app = FastAPI(title="DockSentinel dashboard")
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")   # autoescapes logs/messages

    def store() -> Store:
        # One connection per request: SQLite connections must not be shared across threads.
        return Store(db_path)

    @app.get("/")
    def index(request: Request):
        st = store()
        return templates.TemplateResponse(request, "index.html", {
            "incidents": st.recent(100), "stats": st.stats()})

    @app.get("/incidents/{incident_id}")
    def detail(request: Request, incident_id: int):
        st = store()
        row = st.get(incident_id)
        if row is None:
            raise HTTPException(404, "No such incident")
        return templates.TemplateResponse(request, "detail.html", {"i": row})

    @app.get("/api/stats")
    def api_stats():
        return store().stats()

    return app
