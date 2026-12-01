"""Visão geral do painel."""

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.models.user import User
from app.services import alert_filter, dashboard
from app.web.auth import current_user, verify_csrf
from app.web.templating import render

router = APIRouter()

CHANNEL_FILTERS = [("", "Todos"), ("ml", "Mercado Livre"), ("shopee", "Shopee")]


@router.get("/")
def overview(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    from app.agents.config import has_real_data
    from app.services.charts import bar_chart, daily_points
    from app.services.month import month_summary
    from app.services.store_settings import get_setting

    points = daily_points(db, 30, float(get_setting(db, "tax_rate_pct") or 0), demo=not has_real_data(db))
    ov = dashboard.overview(db)
    return render(request, "overview.html", {
        "ov": ov,
        "attention": alert_filter.apply(ov.alerts, alert_filter.hidden_for(db, user.id)),
        "month": month_summary(db),
        "revenue_chart": bar_chart(points, "revenue", height=220),
        "chart_total": sum(p.revenue for p in points),
        "columns": dashboard.kanban(db),
        "channel": "",
        "channel_filters": CHANNEL_FILTERS,
    }, db=db)


@router.post("/avisos/filtro", dependencies=[Depends(verify_csrf)])
async def save_alert_filter(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Guarda os tipos de aviso que a pessoa quer ver em "O que pede atenção hoje"."""
    form = await request.form()
    shown = [] if form.get("todos") == "0" else (
        list(alert_filter.CATEGORIES) + [alert_filter.OTHER] if form.get("todos") == "1" else form.getlist("tipo"))
    alert_filter.save_hidden(db, user.id, [str(v) for v in shown])
    db.commit()
    return RedirectResponse("/#atencao", status_code=303)


@router.get("/parciais/pedidos")
def orders_partial(request: Request, canal: str = "", db: Session = Depends(get_db),
                   _user: User = Depends(current_user)):
    """Só o quadro de pedidos — usado pelo filtro Todos / Mercado Livre / Shopee."""
    return render(request, "partials/kanban.html", {
        "columns": dashboard.kanban(db, canal or None),
        "channel": canal,
        "channel_filters": CHANNEL_FILTERS,
    })


@router.get("/parciais/agentes")
def agents_partial(request: Request, db: Session = Depends(get_db), _user: User = Depends(current_user)):
    """Lista 'Agentes agora' — atualizada sozinha a cada minuto."""
    return render(request, "partials/agents.html", {"ov": dashboard.overview(db)})
