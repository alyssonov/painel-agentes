"""Aplicação web (painel). Inicie com `make dev`."""

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.exc import OperationalError, ProgrammingError
from starlette.middleware.sessions import SessionMiddleware

from app.agents.registry import ensure_agents
from app.config import get_settings
from app.core.db import get_sessionmaker
from app.fake_data.seed import refresh_demo_if_stale
from app.web.auth import (
    CsrfFailed,
    LoginRequired,
    PermissionDenied,
    csrf_failed_handler,
    login_required_handler,
    permission_denied_handler,
)
from app.web.middleware import SecurityHeadersMiddleware
from app.web.routes import (
    ads,
    state_taxes,
    returns,
    search,
    automations,
    agents,
    appearance,
    assistant,
    bulk_listings,
    bulk_pricing,
    auth,
    dashboard,
    finance,
    history,
    integrations,
    labels,
    listings,
    orders,
    packing,
    postsale,
    pricing,
    products,
    purchases,
    questions,
    report_pages,
    reports,
    reputation,
    sections,
    tasks,
    team,
)

logger = logging.getLogger("painel")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings = get_settings()
    settings.check_ready()
    with get_sessionmaker()() as db:
        try:
            ensure_agents(db)
        except (OperationalError, ProgrammingError) as exc:
            raise RuntimeError("Banco sem tabelas. Rode `make migrate` antes de subir o painel.") from exc
        if settings.dry_run and refresh_demo_if_stale(db):
            logger.info("Modo simulação: dados de exemplo de hoje gerados.")
    yield


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title="Gerente do Ano", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    # Ordem: o último adicionado roda primeiro.
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(
        SessionMiddleware,
        secret_key=settings.secret_key or "inseguro-apenas-para-erro-de-config",
        session_cookie="painel_sessao",
        max_age=settings.session_max_age_hours * 3600,
        same_site="lax",
        https_only=settings.session_cookie_secure,
    )

    app.add_exception_handler(LoginRequired, login_required_handler)
    app.add_exception_handler(CsrfFailed, csrf_failed_handler)
    app.add_exception_handler(PermissionDenied, permission_denied_handler)

    static_dir = Path(__file__).parent / "web" / "static"
    app.mount("/static", StaticFiles(directory=static_dir), name="static")

    app.include_router(auth.router)
    app.include_router(dashboard.router)
    app.include_router(sections.router)
    app.include_router(integrations.router)
    app.include_router(labels.router)
    app.include_router(reputation.router)
    app.include_router(bulk_listings.router)
    app.include_router(questions.router)
    app.include_router(postsale.router)
    app.include_router(returns.router)
    app.include_router(orders.router)
    app.include_router(search.router)
    app.include_router(appearance.router)
    app.include_router(products.router)
    app.include_router(purchases.router)
    app.include_router(listings.router)
    app.include_router(bulk_pricing.router)
    app.include_router(pricing.router)
    app.include_router(assistant.router)
    app.include_router(agents.router)
    app.include_router(automations.router)
    app.include_router(finance.router)
    app.include_router(ads.router)
    app.include_router(state_taxes.router)
    app.include_router(reports.router)
    app.include_router(report_pages.router)
    app.include_router(team.router)
    app.include_router(history.router)
    app.include_router(packing.router)
    app.include_router(tasks.router)

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon():
        """Ícone da aba do navegador (o robô da logo)."""
        return FileResponse(static_dir / "img" / "favicon.ico", media_type="image/x-icon")

    @app.get("/saude", include_in_schema=False)
    def health():
        """Verificação de saúde usada pelo Docker. Não exige login e não expõe dados."""
        try:
            with get_sessionmaker()() as db:
                db.execute(text("SELECT 1"))
        except Exception:  # noqa: BLE001 - qualquer falha de banco = fora do ar
            return JSONResponse({"status": "erro", "banco": "indisponível"}, status_code=503)
        return {"status": "ok"}

    return app


app = create_app()
