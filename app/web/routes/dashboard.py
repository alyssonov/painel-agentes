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
    from app.core.db import utcnow
    from app.core.timeutil import local_today
    from app.services.goal import get_goal, goal_view

    ov = dashboard.overview(db)
    month = month_summary(db)
    return render(request, "overview.html", {
        "ov": ov,
        "goal": goal_view(get_goal(db), month.current.revenue, local_today(), utcnow()),
        "my_tasks": _my_tasks(db, user),
        "attention": alert_filter.apply(ov.alerts, alert_filter.hidden_for(db, user.id)),
        "month": month,
        "revenue_chart": bar_chart(points, "revenue", height=220),
        "chart_total": sum(p.revenue for p in points),
        "columns": dashboard.kanban(db),
        "channel": "",
        "channel_filters": CHANNEL_FILTERS,
    }, db=db)


@router.post("/meta", dependencies=[Depends(verify_csrf)])
async def save_goal(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Meta de faturamento do mês (vazio ou 0 = sem meta)."""
    from app.core import audit
    from app.services.pricing_calc import parse_money
    from app.services.goal import get_goal, set_goal
    from app.web.templating import flash

    form = await request.form()
    import re
    text = str(form.get("meta") or "").strip().replace("R$", "").replace(" ", "")
    if re.fullmatch(r"\d{1,3}(\.\d{3})+", text):  # "120.000" = cento e vinte mil
        text = text.replace(".", "")
    cents = parse_money(text) or 0
    before = get_goal(db)
    set_goal(db, cents)
    audit.record(db, actor=f"user:{user.id}", event="loja.meta_do_mes",
                 details={"antes": before, "depois": max(0, cents)})
    db.commit()
    flash(request, "Meta do mês salva." if cents else "Meta do mês retirada.")
    return RedirectResponse("/#meta", status_code=303)


@router.post("/avisos/filtro", dependencies=[Depends(verify_csrf)])
async def save_alert_filter(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Guarda os tipos de aviso que a pessoa quer ver em "O que pede atenção hoje"."""
    form = await request.form()
    shown = [] if form.get("todos") == "0" else (
        list(alert_filter.CATEGORIES) + [alert_filter.OTHER] if form.get("todos") == "1" else form.getlist("tipo"))
    alert_filter.save_hidden(db, user.id, [str(v) for v in shown])
    db.commit()
    return RedirectResponse("/#atencao", status_code=303)


def _my_tasks(db: Session, user: User) -> dict | None:
    """Tarefas de hoje da pessoa (e as de qualquer um): quantas faltam, para o lembrete da Visão geral."""
    from app.core.timeutil import local_today
    from app.services.tasks import for_user, today_tasks

    items = for_user(today_tasks(db, local_today()), user.id)
    if not items:
        return None
    pending = [i for i in items if not i.done]
    return {"total": len(items), "pending": len(pending), "next": pending[0].task if pending else None}


def _tv_context(db: Session) -> dict:
    """Números do modo TV: só operação (sem valores nem nomes de clientes — a TV fica à vista)."""
    from app.core.db import utcnow
    from app.core.timeutil import to_local
    from app.models.enums import KanbanStatus

    columns = dashboard.kanban(db)
    by = {c.status: c for c in columns}
    pending = by[KanbanStatus.TO_PICK].orders + by[KanbanStatus.PACKED].orders
    late = [o for o in by[KanbanStatus.PROBLEM].orders if o.time_label == "atrasado"]
    problems = [o for o in by[KanbanStatus.PROBLEM].orders if o.time_label != "atrasado"]
    shipped = len(by[KanbanStatus.SHIPPED].orders)
    total = shipped + len(pending) + len(by[KanbanStatus.PROBLEM].orders)
    return {
        "columns": columns, "next": (late + pending)[:12], "late": len(late), "problems": len(problems),
        "shipped": shipped, "total": total, "pct": round(shipped / total * 100) if total else 100,
        "updated": to_local(utcnow()).strftime("%H:%M"), "real": dashboard.has_real_data(db),
    }


@router.get("/calendario")
def calendar_page(request: Request, db: Session = Depends(get_db), _user: User = Depends(current_user)):
    """Datas fortes de venda dos próximos meses, com o que vendeu na mesma época do ano passado."""
    from app.core.timeutil import local_today
    from app.services.sales_calendar import LEAD_DAYS, upcoming

    return render(request, "calendar.html", {"dates": upcoming(db, local_today()), "lead": LEAD_DAYS}, db=db)


@router.get("/tv")
def tv_page(request: Request, db: Session = Depends(get_db), _user: User = Depends(current_user)):
    """Modo TV do galpão: tela cheia com os envios de hoje; atualiza sozinha a cada minuto."""
    return render(request, "tv.html", _tv_context(db), db=db)


@router.get("/tv/parcial")
def tv_partial(request: Request, db: Session = Depends(get_db), _user: User = Depends(current_user)):
    return render(request, "partials/tv_board.html", _tv_context(db))


@router.get("/avisos/novidades")
def live_news(desde: str = "", db: Session = Depends(get_db), _user: User = Depends(current_user)):
    """O que chegou desde a última consulta (avisos com som no navegador)."""
    from datetime import datetime

    from fastapi.responses import JSONResponse

    from app.services.live_news import news_since

    try:
        since = datetime.fromisoformat(desde) if desde else None
    except ValueError:
        since = None
    news = news_since(db, since)
    return JSONResponse({"agora": news.now, "itens": news.items}, headers={"Cache-Control": "no-store"})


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
