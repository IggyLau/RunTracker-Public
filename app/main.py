"""Life tracker — entry point.

Each area of life is a module under app/modules/ with its own router.
Running is the first one; add e.g. app/modules/sleep/ the same way later.
"""
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

from .modules.autosync.routes import router as autosync_router
from .modules.health.routes import router as health_router
from .modules.lab.routes import router as lab_router
from .modules.running.routes import router as running_router

# No public /docs or /openapi.json: they would map every route for an attacker.
app = FastAPI(title="Life Tracker", docs_url=None, redoc_url=None, openapi_url=None)

SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
                               "img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'self' https://www.strava.com",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "geolocation=(), camera=(), microphone=()",
    "Strict-Transport-Security": "max-age=63072000; includeSubDomains",
    "Cache-Control": "no-store",
}


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    for k, v in SECURITY_HEADERS.items():
        response.headers.setdefault(k, v)
    return response
app.mount("/static", StaticFiles(directory=str(Path(__file__).parent / "static")), name="static")
app.include_router(running_router)
app.include_router(health_router)
app.include_router(lab_router)
app.include_router(autosync_router)


@app.get("/")
def home():
    return RedirectResponse("/running/")


@app.get("/healthz")
def healthz():
    return {"ok": True}
