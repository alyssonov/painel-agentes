"""Visão geral do painel."""

from urllib.parse import urlencode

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
    from app.services.revenue_view import RANGES, month_options, revenue_view
    from app.services.month import CHANNEL_PERIODS, channels_for, month_summary
    from app.services.store_settings import get_setting

    from app.core.db import utcnow
    from app.core.timeutil import local_today
    from app.services.goal import break_even_view, get_goal, goal_view

    from app.services import overview_extras as extras

    ov = dashboard.overview(db)
    month = month_summary(db)
    today, now = local_today(), utcnow()
    goal = goal_view(get_goal(db), month.current.revenue, today, now)
    break_even = break_even_view(db, today) if user.can("ver_financeiro") else None
    # Filtros da página: comparar (dia/semana/mês), medida do gráfico, período e medida do ranking.
    q = {k: v for k, v in request.query_params.items() if k in ("comparar", "medida", "mais", "por", "canais", "canais_por", "fat", "fat_mes", "fat_comp")}
    top_period = q.get("mais", "semana") if q.get("mais") in extras.TOP_PERIODS else "semana"
    top_metric = "valor" if q.get("por") == "valor" else "unidades"
    mk_period = q.get("canais") if q.get("canais") in CHANNEL_PERIODS else "mes"
    return render(request, "overview.html", {
        # Largura do desenho perto da do quadro (que agora divide a linha com os avisos): sem esticar
        # a linha nem as letras dos dias (15/12/2026).
        "hours": extras.compare_chart(db, today, now, q.get("comparar", extras.DEFAULT_MODE), q.get("medida", "valor"),
                                      width=760),
        "compare_modes": extras.COMPARE_MODES,
        "metrics": extras.METRICS,
        "top_products": extras.top_products(db, today, period=top_period, metric=top_metric),
        "top_period": top_period,
        "top_metric": top_metric,
        "top_periods": extras.TOP_PERIODS,
        "top_before": extras.TOP_BEFORE,
        "mk_period": mk_period,
        "mk_metric": "unidades" if q.get("canais_por") == "unidades" else "valor",
        "mk_periods": CHANNEL_PERIODS,
        "mk_channels": channels_for(db, mk_period, month),
        # Endereço da Visão geral mudando só um filtro (os outros continuam como estão).
        "overview_url": lambda **kw: "/?" + urlencode({**q, **kw}),
        # Modo Apple em teste: data por extenso em cima do título (15/12/2026).
        "today_label": extras.long_date(today),
        "alert_action": extras.alert_action,
        "sparks": extras.day_sparks(db, today) if request.session.get("modo_apple") else {},
        "agents_strip": extras.agents_strip(db) if request.session.get("modo_apple") else [],
        "goal_ring": extras.GoalRing(goal.pct) if goal else None,
        "be_ring": extras.GoalRing(break_even.pct) if break_even and break_even.target else None,
        "ov": ov,
        "goal": goal,
        # Ponto de equilíbrio mostra lucro/despesas: só para quem vê o financeiro.
        "break_even": break_even,
        "show_break_even_hint": user.can("lancar_despesas"),
        "my_tasks": _my_tasks(db, user),
        "attention": alert_filter.apply(ov.alerts, alert_filter.hidden_for(db, user.id)),
        "month": month,
        # Faturamento com filtros: 30/60/90 dias ou um mês, com comparação (04/12/2026).
        "rev": revenue_view(db, float(get_setting(db, "tax_rate_pct") or 0), demo=not has_real_data(db),
                            mode=q.get("fat", "30"), month=q.get("fat_mes"), compare=q.get("fat_comp")),
        "rev_ranges": RANGES,
        "rev_months": month_options(db, today),
        "q": q,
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
