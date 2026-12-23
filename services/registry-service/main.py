from fastapi import FastAPI

from catalogs import router as catalogs_router
from errors import register_error_handlers
from farms import router as farms_router
from photos import router as photos_router
from plots import router as plots_router

app = FastAPI(title="AgroPilot registry-service", version="0.1.0")
register_error_handlers(app)
app.include_router(catalogs_router)
app.include_router(farms_router)
app.include_router(plots_router)
app.include_router(photos_router)


@app.get("/health")
def health() -> dict[str, str]:
    # INTENTIONALLY BROKEN - this will cause deploy to fail
    raise RuntimeError("Health check deliberately broken for P3 demo")


@app.get("/")
def root() -> dict[str, str]:
    return {"service": app.title, "status": "ok"}
