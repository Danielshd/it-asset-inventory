"""REST API + one web page. Every endpoint except /health needs the API key."""

from __future__ import annotations

import base64
import binascii
import hmac
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from fastapi.templating import Jinja2Templates

from .models import Asset, AssetIn, AssignIn, HistoryEntry, ReturnIn, StatusIn
from .service import Conflict, InvalidImport, Inventory, NotFound

TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
MAX_IMPORT_BYTES = 2_000_000


def create_app(inventory: Inventory, api_key: str) -> FastAPI:
    if len(api_key) < 16:
        raise ValueError("INVENTORY_API_KEY must be at least 16 characters")
    app = FastAPI(title="it-asset-inventory", version="0.1.0")

    def caller(request: Request) -> str:
        """Accept the key as an X-API-Key header (scripts) or as a Basic-auth password (browsers).

        Returns who is acting, for the history log.
        """
        key = request.headers.get("X-API-Key", "")
        user = request.headers.get("X-Actor", "api")
        auth = request.headers.get("Authorization", "")
        if not key and auth.startswith("Basic "):
            # Browsers resend Basic credentials automatically, even from other sites. Allowing them
            # only for reading means another website cannot make your browser change data (CSRF).
            if request.method not in ("GET", "HEAD"):
                raise HTTPException(401, "Changes need the X-API-Key header; browser sign-in is read-only")
            try:
                user, _, key = base64.b64decode(auth[6:]).decode().partition(":")
            except (binascii.Error, UnicodeDecodeError):
                key = ""
        if not hmac.compare_digest(key.encode(), api_key.encode()):
            raise HTTPException(401, "Missing or wrong API key", headers={"WWW-Authenticate": "Basic"})
        return (user or "api")[:100]

    @app.exception_handler(NotFound)
    async def not_found(_request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=404)

    @app.exception_handler(Conflict)
    async def conflict(_request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.exception_handler(InvalidImport)
    async def invalid_import(_request, exc):
        return JSONResponse({"detail": str(exc), "errors": exc.errors}, status_code=400)

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/", response_class=HTMLResponse)
    def page(request: Request, status: str | None = None, q: str | None = None, _: str = Depends(caller)):
        context = {
            "assets": inventory.search(status=status or None, q=q or None),
            "summary": inventory.summary(),
            "status": status or "",
            "q": q or "",
        }
        return TEMPLATES.TemplateResponse(request, "index.html", context)

    @app.get("/api/assets", response_model=list[Asset])
    def list_assets(status: str | None = None, q: str | None = None, _: str = Depends(caller)):
        return inventory.search(status=status, q=q)

    @app.post("/api/assets", response_model=Asset, status_code=201)
    def create_asset(item: AssetIn, actor: str = Depends(caller)):
        return inventory.create(item, actor)

    @app.get("/api/assets/{tag}", response_model=Asset)
    def get_asset(tag: str, _: str = Depends(caller)):
        return inventory.get(tag)

    @app.post("/api/assets/{tag}/assign", response_model=Asset)
    def assign(tag: str, body: AssignIn, actor: str = Depends(caller)):
        return inventory.assign(tag, body.email, actor, body.note)

    @app.post("/api/assets/{tag}/return", response_model=Asset)
    def return_asset(tag: str, body: ReturnIn, actor: str = Depends(caller)):
        return inventory.return_asset(tag, actor, body.condition, body.note)

    @app.post("/api/assets/{tag}/status", response_model=Asset)
    def change_status(tag: str, body: StatusIn, actor: str = Depends(caller)):
        return inventory.set_status(tag, body.status, actor, body.note)

    @app.get("/api/assets/{tag}/history", response_model=list[HistoryEntry])
    def history(tag: str, _: str = Depends(caller)):
        return inventory.history(tag)

    @app.get("/api/people/{email}/assets", response_model=list[Asset])
    def assets_of_person(email: str, _: str = Depends(caller)):
        """What does this person have? Used during offboarding to collect equipment."""
        return inventory.search(assigned_to=email)

    @app.get("/api/summary")
    def summary(_: str = Depends(caller)):
        return inventory.summary()

    @app.get("/api/export.csv", response_class=PlainTextResponse)
    def export(_: str = Depends(caller)):
        return PlainTextResponse(
            inventory.export_csv(),
            media_type="text/csv",
            headers={"Content-Disposition": 'attachment; filename="assets.csv"'},
        )

    @app.post("/api/import")
    async def import_csv(request: Request, actor: str = Depends(caller)):
        content_type = request.headers.get("Content-Type", "").split(";")[0].strip().lower()
        if content_type not in ("text/csv", "application/csv"):
            raise HTTPException(415, "Send the file with Content-Type: text/csv")
        body = await request.body()
        if len(body) > MAX_IMPORT_BYTES:
            raise HTTPException(413, "CSV file too large")
        try:
            text = body.decode("utf-8-sig")  # tolerate the byte-order mark Excel adds
        except UnicodeDecodeError as exc:
            raise HTTPException(400, "CSV must be UTF-8") from exc
        return {"imported": inventory.import_csv(text, actor)}

    return app
