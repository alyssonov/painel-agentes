"""Páginas "Estoque e preços" e "Margem real" (Fase 4)."""

from datetime import timedelta

import csv
import io

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.agents.config import agent_rules, has_real_data
from app.core.db import get_db, utcnow
from app.core.timeutil import local_day_bounds_utc, local_today, to_local
from app.agents.prices import VERDICT_LABELS
from app.core import actions, audit
from app.core.text import plural
from app.models import Action, Agent, Order, Payment, PriceReference
from app.models.enums import CHANNEL_LABELS, ActionStatus, ActionType, Channel, KanbanStatus
from app.services.dashboard import money_confirmed, order_margin
from app.models.user import User
from app.core.money import format_brl
from app.services.margin_report import margin_report
from app.services.abc import CLASS_INFO, abc_curve
from app.services.charts import bar_chart, daily_points, sales_heatmap
from app.services.idle import IDLE_LABELS, idle_products
from app.services.receivables import forecast
from app.services.purchase import URGENCY_LABELS, purchase_suggestions
from app.services.stock import stock_rows
from app.services.store_settings import get_setting
from app.web.auth import current_user, verify_csrf
from app.web.templating import flash, render
from app.services.store_settings import other_costs_cents
from app.services.costs import unit_cost

router = APIRouter()

PERIODS = [("hoje", "Hoje"), ("7", "7 dias"), ("30", "30 dias")]
STATUS_LABELS = {"esgotado": ("Esgotado", "erro"), "baixo": ("Acabando", "atencao"), "ok": ("Em dia", "ok"),
                 "parado": ("Sem vendas", "pausado"), "sem_info": ("Sem leitura", "info")}


def _rules(db: Session, slug: str) -> dict[str, float]:
    agent = db.scalar(select(Agent).where(Agent.slug == slug))
    return agent_rules(agent) if agent else {}


@router.get("/estoque-precos")
def stock_page(request: Request, filtro: str = "atencao", db: Session = Depends(get_db),
               user: User = Depends(current_user)):
    rules = _rules(db, "estoque")
    rows = stock_rows(db, window_days=int(rules.get("janela_vendas_dias", 30)),
                      alert_days=rules.get("dias_alerta", 7), tolerance=int(rules.get("tolerancia_divergencia", 0)),
                      demo=not has_real_data(db))
    counts = {
        "esgotado": sum(r.status == "esgotado" for r in rows),
        "baixo": sum(r.status == "baixo" for r in rows),
        "divergencia": sum(r.diverges for r in rows),
        "ok": sum(r.status == "ok" for r in rows),
    }
    shown = rows if filtro == "todos" else [r for r in rows if r.status in ("esgotado", "baixo") or r.diverges]
    lead, coverage = _purchase_rules(rules)
    purchase = purchase_suggestions(db, rows, lead_days=lead, coverage_days=coverage)
    idle_days, excess_days = int(rules.get("dias_sem_venda", 60)), int(rules.get("excesso_dias", 180))
    idle = idle_products(db, rows, idle_days=idle_days, excess_days=excess_days, demo=not has_real_data(db))
    price_queue, _watch = _price_view(db)
    from app.services.sales_drop import BASE_WEEKS, MIN_WEEKS, QUIET_DAYS, stopped_products

    stopped = stopped_products(db, demo=not has_real_data(db), available={r.product_id: r.available for r in rows})
    return render(request, "stock.html", {
        "stopped": stopped, "quiet_days": QUIET_DAYS, "base_weeks": BASE_WEEKS, "min_weeks": MIN_WEEKS,
        "price_queue": price_queue,
        "idle": idle, "idle_labels": IDLE_LABELS, "idle_history_note": has_real_data(db) and not idle.history_complete, "idle_days": idle_days, "excess_days": excess_days,
        "idle_since": to_local(idle.history_since).strftime("%d/%m/%Y") if idle.history_since else None,
        "rows": shown, "total": len(rows), "counts": counts, "filtro": filtro, "status_labels": STATUS_LABELS,
        "window": int(rules.get("janela_vendas_dias", 30)), "alert_days": int(rules.get("dias_alerta", 7)),
        "purchase": purchase, "purchase_total": sum(i.total_cost_cents for i in purchase),
        "missing_cost": sum(1 for i in purchase if not i.unit_cost_cents), "urgency_labels": URGENCY_LABELS,
        "lead": int(lead), "coverage": int(coverage),
    }, db=db)


def _purchase_rules(rules: dict[str, float]) -> tuple[float, float]:
    return rules.get("prazo_fornecedor_dias", 10), rules.get("cobertura_dias", 30)


@router.get("/estoque-precos/sugestao-de-compra.csv")
def purchase_csv(db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Planilha da sugestão de compra (abre no Excel: separador ";" e acentos corretos)."""
    rules = _rules(db, "estoque")
    rows = stock_rows(db, window_days=int(rules.get("janela_vendas_dias", 30)), demo=not has_real_data(db))
    lead, coverage = _purchase_rules(rules)
    out = io.StringIO()
    writer = csv.writer(out, delimiter=";")
    writer.writerow(["SKU", "Produto", "Disponível no Olist", "A caminho", "Vendas por dia", "Dura (dias)",
                     "Comprar (unidades)", "Custo unitário", "Custo total", "Urgência", "Fornecedor"])
    for item in purchase_suggestions(db, rows, lead_days=lead, coverage_days=coverage):
        writer.writerow([item.sku, item.name, item.available, item.on_order, f"{item.avg_daily:.1f}".replace(".", ","),
                         f"{item.days_left:.0f}" if item.days_left is not None else "", item.quantity,
                         format_brl(item.unit_cost_cents) if item.unit_cost_cents else "sem custo",
                         format_brl(item.total_cost_cents) if item.unit_cost_cents else "",
                         URGENCY_LABELS[item.urgency][0], item.supplier or ""])
    filename = f"sugestao-de-compra-{local_today():%Y-%m-%d}.csv"
    return Response("\ufeff" + out.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


MARGIN_PERIODS = PERIODS + [("mes", "Este mês"), ("90", "90 dias")]
MARGIN_FILTERS = [("", "Todos"), ("abaixo", "Com margem abaixo de…"), ("acima", "Com margem acima de…")]


def _margin_period(periodo: str):
    """Início e fim (UTC) do período escolhido na tela Lucro real."""
    if periodo == "hoje":
        return local_day_bounds_utc(local_today())
    if periodo == "mes":
        return local_day_bounds_utc(local_today().replace(day=1))[0], utcnow()
    end = utcnow()
    return end - timedelta(days=int(periodo)), end


def _parse_pct(text: str | None) -> float | None:
    try:
        return float(str(text).replace(",", ".")) if text not in (None, "") else None
    except ValueError:
        return None


def filter_products(products, filtro: str, pct: float | None):
    """Filtro "margem abaixo/acima de X%" da lista por produto (sem filtro: todos)."""
    if filtro not in ("abaixo", "acima") or pct is None:
        return list(products)
    def margin(p):
        return p.margin_pct if p.margin_pct is not None else 0.0
    if filtro == "abaixo":
        return [p for p in products if margin(p) < pct]
    return [p for p in products if margin(p) >= pct]


def _margin_data(db: Session, periodo: str, filtro: str, pct: str | None):
    periodo = periodo if periodo in dict(MARGIN_PERIODS) else "7"
    start, end = _margin_period(periodo)
    tax = float(get_setting(db, "tax_rate_pct") or 0)
    report = margin_report(db, start, end, tax, demo=not has_real_data(db))
    filtro = filtro if filtro in dict(MARGIN_FILTERS) else ""
    value = _parse_pct(pct)
    return periodo, tax, report, filtro, value, filter_products(report.products, filtro, value)


@router.get("/margem")
def margin_page(request: Request, periodo: str = "7", filtro: str = "", pct: str | None = None,
                db: Session = Depends(get_db), user: User = Depends(current_user)):
    periodo, tax, report, filtro, value, products = _margin_data(db, periodo, filtro, pct)
    min_margin = _rules(db, "margem").get("margem_minima_pct", 5)
    return render(request, "margin.html", {
        "r": report, "periodo": periodo, "periods": MARGIN_PERIODS, "tax_rate": tax, "min_margin": min_margin,
        "products": products, "filtro": filtro, "filters": MARGIN_FILTERS,
        "pct": ("%g" % value).replace(".", ",") if value is not None else "",
        "period_label": dict(MARGIN_PERIODS)[periodo],
        "loss_orders": [{"o": o, "when": to_local(o.ordered_at).strftime("%d/%m %H:%M")} for o in report.loss_orders[:30]],
    }, db=db)


@router.get("/margem/marketplaces")
def margin_channels_page(request: Request, ver: str = "todos", db: Session = Depends(get_db),
                         user: User = Depends(current_user)):
    """Mercado Livre × Shopee por produto (30 dias) e produtos com a margem em queda neste mês."""
    from app.services.product_compare import COMPARE_DAYS, DROP_PP, channel_compare, margin_drops

    demo = not has_real_data(db)
    ver = ver if ver in ("todos", "dois", "um") else "todos"
    rows = channel_compare(db, demo=demo)
    shown = [r for r in rows if ver == "todos" or (ver == "dois") == r.both]
    return render(request, "margin_channels.html", {
        "rows": shown, "all_rows": rows, "ver": ver, "days": COMPARE_DAYS, "drops": margin_drops(db, demo=demo),
        "drop_pp": DROP_PP}, db=db)


@router.get("/margem/frete")
def heavy_fees_page(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Produtos em que taxa + frete do marketplace comem boa parte da venda (últimos 30 dias)."""
    from app.services.product_compare import COMPARE_DAYS, heavy_fees, heavy_fees_pct

    rows, sold = heavy_fees(db, demo=not has_real_data(db))
    return render(request, "margin_fees.html", {"rows": rows, "sold": sold, "days": COMPARE_DAYS,
                                                "limit": heavy_fees_pct(db),
                                                "lost": sum(r.lost_cents for r in rows)}, db=db)


@router.post("/margem/frete", dependencies=[Depends(verify_csrf)])
def heavy_fees_save(request: Request, limite: str = Form(""), db: Session = Depends(get_db),
                    user: User = Depends(current_user)):
    """Guarda o limite de taxa + frete (% da venda) acima do qual o produto aparece na lista."""
    from app.services.product_compare import heavy_fees_pct
    from app.services.store_settings import set_setting

    try:
        value = float(limite.replace(",", ".").replace("%", "").strip())
    except ValueError:
        value = 0
    if not 10 <= value <= 80:
        flash(request, "Informe um limite entre 10% e 80%.", "erro")
        return RedirectResponse("/margem/frete", status_code=303)
    before = heavy_fees_pct(db)
    set_setting(db, "frete_pesado_pct", value)
    audit.record(db, actor=f"user:{user.id}", event="loja.frete_pesado", target_type="regra",
                 target_id="frete_pesado_pct", details={"antes": before, "depois": value})
    db.commit()
    flash(request, f"Pronto: mostra os produtos com taxa + frete acima de {value:g}% da venda.".replace(".", ",", 1))
    return RedirectResponse("/margem/frete", status_code=303)


@router.get("/margem/produtos.csv")
def margin_products_csv(periodo: str = "7", filtro: str = "", pct: str | None = None,
                        db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Planilha do lucro por produto, com o mesmo período e filtro da tela (abre no Excel)."""
    periodo, _tax, _report, filtro, value, products = _margin_data(db, periodo, filtro, pct)
    out = io.StringIO()
    writer = csv.writer(out, delimiter=";")
    writer.writerow(["SKU", "Produto", "Unidades", "Faturamento", "Lucro real", "Margem (%)", "Observação"])
    for p in products:
        notes = [n for n, on in (("sem custo", p.missing_cost), ("taxa estimada", p.missing_fees)) if on]
        writer.writerow([p.sku, p.name, p.units, format_brl(p.revenue), format_brl(p.profit),
                         f"{p.margin_pct:.1f}".replace(".", ",") if p.margin_pct is not None else "",
                         ", ".join(notes)])
    suffix = f"-{filtro}-{value:g}" if filtro and value is not None else ""
    filename = f"lucro-por-produto-{periodo}{suffix}-{local_today():%Y-%m-%d}.csv"
    return Response("\ufeff" + out.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


ABC_PERIODS = [("30", "30 dias"), ("90", "90 dias"), ("120", "120 dias")]
ABC_CRITERIA = [("faturamento", "Por faturamento"), ("lucro", "Por lucro real")]


def _abc(db: Session, periodo: str, criterio: str):
    end = utcnow()
    start = end - timedelta(days=int(periodo))
    demo = not has_real_data(db)
    report = margin_report(db, start, end, float(get_setting(db, "tax_rate_pct") or 0), demo=demo)
    rows, summary = abc_curve(report.products, criterio)
    oldest = db.scalar(select(func.min(Order.ordered_at)).where(
        Order.is_demo.is_(demo), Order.kanban_status != KanbanStatus.CANCELLED))
    partial = not demo and (oldest is None or oldest > start + timedelta(days=1))
    return rows, summary, report, oldest, partial


@router.get("/margem/curva-abc")
def abc_page(request: Request, periodo: str = "90", criterio: str = "faturamento", db: Session = Depends(get_db),
             user: User = Depends(current_user)):
    periodo = periodo if periodo in dict(ABC_PERIODS) else "90"
    criterio = criterio if criterio in dict(ABC_CRITERIA) else "faturamento"
    rows, summary, report, oldest, partial = _abc(db, periodo, criterio)
    return render(request, "abc.html", {
        "rows": rows, "summary": summary, "class_info": CLASS_INFO, "periodo": periodo, "criterio": criterio,
        "periods": ABC_PERIODS, "criteria": ABC_CRITERIA, "partial": partial,
        "oldest": to_local(oldest).strftime("%d/%m/%Y") if oldest else None,
        "missing_cost": report.products_missing_cost,
    }, db=db)


@router.get("/margem/curva-abc.csv")
def abc_csv(periodo: str = "90", criterio: str = "faturamento", db: Session = Depends(get_db),
            user: User = Depends(current_user)):
    """Planilha da curva ABC (separador ";" e acentos corretos para o Excel)."""
    periodo = periodo if periodo in dict(ABC_PERIODS) else "90"
    criterio = criterio if criterio in dict(ABC_CRITERIA) else "faturamento"
    rows, *_ = _abc(db, periodo, criterio)
    out = io.StringIO()
    writer = csv.writer(out, delimiter=";")
    writer.writerow(["Posição", "Classe", "SKU", "Produto", "Unidades", "Faturamento", "Lucro real",
                     "% do total", "% acumulado"])
    for position, row in enumerate(rows, 1):
        p = row.product
        writer.writerow([position, row.cls, p.sku, p.name, p.units, format_brl(p.revenue), format_brl(p.profit),
                         f"{row.share:.1f}".replace(".", ","), f"{row.cumulative:.1f}".replace(".", ",")])
    filename = f"curva-abc-{criterio}-{periodo}dias-{local_today():%Y-%m-%d}.csv"
    return Response("\ufeff" + out.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


STATE_CRITERIA = [("faturamento", "Faturamento"), ("pedidos", "Pedidos")]
STATE_CHANNELS = [("", "Todos"), ("ml", "Mercado Livre"), ("shopee", "Shopee")]


@router.get("/margem/estados")
def states_old(request: Request):
    """Endereço antigo: Vendas por estado virou Precificação → Impostos e custos."""
    query = request.url.query
    return RedirectResponse("/precificacao/impostos" + (f"?{query}" if query else ""), status_code=303)


@router.get("/precificacao/impostos")
def states_page(request: Request, periodo: str = "mes", criterio: str = "faturamento", canal: str = "",
                db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Impostos e custos (Precificação): imposto e custo por venda usados nas contas, imposto por
    estado e — para quem vê o financeiro — o mapa das vendas por estado que pesa a média."""
    from app.services.brazil_map import CREDIT, VIEWBOX
    from app.services.states import states_view

    periodo = periodo if periodo in dict(MARGIN_PERIODS) else "mes"
    criterio = criterio if criterio in dict(STATE_CRITERIA) else "faturamento"
    canal = canal if canal in dict(STATE_CHANNELS) else ""
    start, end = _margin_period(periodo)
    demo = not has_real_data(db)
    view = states_view(db, start, end, by=criterio, channel=canal, demo=demo)
    # Imposto por estado (a função principal desta página): dados da empresa + % de cada estado.
    from app.services import state_taxes as st
    from app.services.store_settings import get_setting
    from app.web.routes.state_taxes import fmt_pct

    tax = st.tax_view(db, demo=demo)
    return render(request, "states.html", {
        "v": view, "periodo": periodo, "periods": MARGIN_PERIODS, "criterio": criterio, "criteria": STATE_CRITERIA,
        "canal": canal, "channels": STATE_CHANNELS, "viewbox": VIEWBOX, "credit": CREDIT,
        "tax": tax, "cfg": tax.cfg, "company": tax.company, "tax_by_uf": {r.uf: r.used for r in tax.rows},
        "regimes": st.REGIMES, "ufs": sorted(st.RATES), "names": st.NAMES, "fmt_pct": fmt_pct,
        "current_tax": float(get_setting(db, "tax_rate_pct") or 0),
        "min_invoices": st.MIN_INVOICES, "source": st.SOURCE,
        "other_costs_cents": int(get_setting(db, "other_costs_cents") or 0),
        "tax_rate_is_demo": bool(get_setting(db, "tax_rate_is_demo")),
        "pricing_tab": "impostos",
    }, db=db)


WEEKDAYS = ["seg", "ter", "qua", "qui", "sex", "sáb", "dom"]


@router.get("/margem/recebimentos")
def receivables_page(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    result = forecast(db, demo=not has_real_data(db))
    today = local_today()
    days = [{"label": "Hoje" if d.day == today else "Amanhã" if d.day == today + timedelta(days=1)
             else f"{WEEKDAYS[d.day.weekday()]} {d.day:%d/%m}", "d": d} for d in result.days]
    # Calendário (sugestão 13, 05/12/2026): um quadradinho por dia, de hoje a 30 dias, com o azul
    # mais forte nos dias de mais dinheiro (nível 0 a 4, proporcional ao maior dia).
    by_day = {d.day: d for d in result.days}
    top = result.max_day_cents or 1
    # Vai até o último dia com dinheiro previsto (sem quadradinhos vazios no fim).
    last = max((d.day for d in result.days), default=today)
    cells = []
    for i in range(min(31, (last - today).days + 1)):
        day = today + timedelta(days=i)
        d = by_day.get(day)
        net = d.net_cents if d else 0
        cells.append({"day": day, "today": i == 0, "payments": d.payments if d else 0, "net_cents": net,
                      "level": min(4, -(-net * 4 // top)) if net > 0 else 0})
    return render(request, "receivables.html", {
        "f": result, "days": days, "cells": cells, "pad": today.weekday(), "weekdays": WEEKDAYS,
    }, db=db)


CHART_PERIODS = [("30", "30 dias"), ("90", "90 dias")]


@router.get("/margem/graficos")
def charts_page(request: Request, periodo: str = "30", db: Session = Depends(get_db),
                user: User = Depends(current_user)):
    periodo = periodo if periodo in dict(CHART_PERIODS) else "30"
    days = int(periodo)
    demo = not has_real_data(db)
    points = daily_points(db, days, float(get_setting(db, "tax_rate_pct") or 0), demo=demo)
    revenue, profit = sum(p.revenue for p in points), sum(p.profit for p in points)
    best = max(points, key=lambda p: p.revenue) if points else None
    oldest = db.scalar(select(func.min(Order.ordered_at)).where(
        Order.is_demo.is_(demo), Order.kanban_status != KanbanStatus.CANCELLED))
    partial = not demo and (oldest is None or to_local(oldest).date() > points[0].day)
    return render(request, "charts.html", {
        "periodo": periodo, "periods": CHART_PERIODS, "points": points,
        "revenue_chart": bar_chart(points, "revenue"), "profit_chart": bar_chart(points, "profit"),
        "revenue": revenue, "profit": profit, "margin": profit / revenue * 100 if revenue else None,
        "avg_day": revenue // days if days else 0, "best": best,
        "loss_days": sum(1 for p in points if p.profit < 0),
        "partial": partial, "oldest": to_local(oldest).strftime("%d/%m/%Y") if oldest else None,
        "heat": sales_heatmap(db, demo=demo),
    }, db=db)


def _find_order(db: Session, number: str) -> Order | None:
    """Acha a venda pelo número do Mercado Livre (venda ou pacote), da Shopee ou do pedido no Olist."""
    number = "".join(number.split()).lstrip("#")
    if not number:
        return None
    demo = not has_real_data(db)
    base = select(Order).where(Order.is_demo.is_(demo))
    return (db.scalar(base.where(Order.external_id == number))
            or db.scalar(base.where(Order.olist_number == number))
            or db.scalar(base.where(Order.olist_id == number)))


@router.get("/margem/venda")
def sale_lookup(request: Request, numero: str = "", db: Session = Depends(get_db),
                user: User = Depends(current_user)):
    """Conferir uma venda: busca pelo número e mostra a conta do lucro linha por linha."""
    order = _find_order(db, numero) if numero else None
    if order is not None:
        return RedirectResponse(f"/margem/venda/{order.id}", status_code=303)
    demo = not has_real_data(db)
    recent = list(db.scalars(select(Order).where(Order.is_demo.is_(demo), Order.kanban_status != KanbanStatus.CANCELLED)
                             .order_by(Order.ordered_at.desc()).limit(30)))
    return render(request, "sale.html", {"order": None, "numero": numero, "not_found": bool(numero),
                                         "recent": recent}, db=db)


@router.get("/margem/venda/{order_id}")
def sale_detail(request: Request, order_id: int, db: Session = Depends(get_db), user: User = Depends(current_user)):
    order = db.get(Order, order_id)
    if order is None:
        return RedirectResponse("/margem/venda", status_code=303)
    tax = float(get_setting(db, "tax_rate_pct") or 0)
    m = order_margin(order, tax, other_costs_cents(db))
    payments = list(db.scalars(select(Payment).where(Payment.channel == order.channel,
                                                     Payment.order_ref == order.external_id)
                               .order_by(Payment.approved_at)))
    items = [{"title": i.title, "sku": i.sku, "qty": i.quantity, "price": i.unit_price_cents,
              "unit_cost": unit_cost(i.product),
              "missing_cost": not unit_cost(i.product)} for i in order.items]
    return render(request, "sale.html", {
        "order": order, "m": m, "tax_rate": tax, "items": items, "payments": payments,
        "confirmed": money_confirmed(order), "channel_label": CHANNEL_LABELS.get(Channel(order.channel), order.channel),
        "when": to_local(order.ordered_at).strftime("%d/%m/%Y às %H:%M"), "numero": "", "recent": [],
    }, db=db)



@router.get("/precificacao/sugestoes")
def price_suggestions_page(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Sugestões do Monitor de preços (saíram da página de Estoque em 03/12/2026)."""
    price_queue, price_watch = _price_view(db)
    return render(request, "price_suggestions.html", {
        "price_queue": price_queue, "price_watch": price_watch, "verdict_labels": VERDICT_LABELS,
    }, db=db)


def _price_view(db: Session):
    """Fila de preços para aprovar + anúncios em que baixar não compensa (só informação)."""
    queue = []
    for action in db.scalars(select(Action).where(
            Action.type == ActionType.UPDATE_PRICE,
            Action.status.in_([ActionStatus.PENDING, ActionStatus.FAILED])).order_by(Action.created_at)):
        ref = db.get(PriceReference, int(action.target_id))
        if ref is not None:
            queue.append({"a": action, "ref": ref, "new": action.payload["price_cents"],
                          "old": action.payload.get("old_cents", ref.current_cents)})
    watch = list(db.scalars(select(PriceReference).where(
        PriceReference.verdict.in_(["abaixo_do_custo", "nao_compensa", "promocao"]))
        .order_by(PriceReference.profit_at_suggested_cents).limit(50)))
    return queue, watch


def _parse_price(text: str) -> int | None:
    """ "61,62" ou "1.234,50" → centavos."""
    clean = (text or "").strip().replace("R$", "").replace(" ", "")
    if "," in clean:
        clean = clean.replace(".", "").replace(",", ".")
    try:
        value = round(float(clean) * 100)
    except ValueError:
        return None
    return value if value >= 100 else None


@router.post("/estoque-precos/preco/{action_id}/aprovar", dependencies=[Depends(verify_csrf)])
def approve_price(request: Request, action_id: int, preco: str = Form(""), db: Session = Depends(get_db),
                  user: User = Depends(current_user)):
    action = db.get(Action, action_id)
    price = _parse_price(preco)
    if action is None or action.type != ActionType.UPDATE_PRICE:
        flash(request, "Sugestão não encontrada.", "erro")
    elif price is None:
        flash(request, "Informe um preço válido (ex.: 61,90).", "erro")
    else:
        try:
            actions.approve(db, action, actor=f"user:{user.id}", edited_payload={**action.payload, "price_cents": price})
            db.commit()
            if action.status == ActionStatus.SIMULATED:
                flash(request, f"Preço {format_brl(price)} aprovado. Modo simulação: nada foi alterado no Mercado Livre.")
            elif action.status == ActionStatus.EXECUTED:
                flash(request, f"Preço alterado para {format_brl(price)} no Mercado Livre.")
            else:
                flash(request, f"O preço não foi alterado: {action.result}", "erro")
        except actions.ActionNotAllowed as exc:
            flash(request, str(exc), "erro")
    return RedirectResponse("/precificacao/sugestoes", status_code=303)


@router.post("/estoque-precos/preco/{action_id}/descartar", dependencies=[Depends(verify_csrf)])
def reject_price(request: Request, action_id: int, db: Session = Depends(get_db), user: User = Depends(current_user)):
    action = db.get(Action, action_id)
    if action is not None and action.type == ActionType.UPDATE_PRICE:
        try:
            actions.reject(db, action, actor=f"user:{user.id}", reason="Descartada no painel")
            db.commit()
            flash(request, "Sugestão descartada. O preço não mudou.")
        except actions.ActionNotAllowed as exc:
            flash(request, str(exc), "erro")
    return RedirectResponse("/precificacao/sugestoes", status_code=303)


@router.get("/estoque-precos/full-shopee")
def shopee_full_page(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Estoque no Full da Shopee: no armazém da Shopee, com a loja e quando acaba. Só leitura."""
    from app.agents.config import has_real_data
    from app.services.full_stock import PARKED_DAYS, SALES_DAYS, send_days
    from app.services.shopee_full import shopee_full_view

    return render(request, "shopee_full.html", {"v": shopee_full_view(db, demo=not has_real_data(db)),
                                                "sales_days": SALES_DAYS, "parked_days": PARKED_DAYS, "send_days": send_days(db, "shopee"),
                                                "days_url": "/estoque-precos/full-shopee/dias"}, db=db)


@router.get("/estoque-precos/full")
def full_page(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Estoque no Full do Mercado Livre: disponível, preso (com motivo) e quando acaba. Só leitura."""
    from app.agents.config import has_real_data
    from app.services.full_stock import PARKED_DAYS, SALES_DAYS, full_view, send_days

    return render(request, "full_stock.html", {"v": full_view(db, demo=not has_real_data(db)),
                                               "sales_days": SALES_DAYS, "parked_days": PARKED_DAYS, "send_days": send_days(db, "ml"),
                                               "days_url": "/estoque-precos/full/dias"}, db=db)


@router.post("/estoque-precos/{tab}/dias", dependencies=[Depends(verify_csrf)])
def full_send_days_save(tab: str, request: Request, days: str = Form(""), db: Session = Depends(get_db),
                        user: User = Depends(current_user)):
    """Guarda abaixo de quantos dias de estoque no Full o painel avisa "Mandar mais" (por marketplace)."""
    from app.services.full_stock import SEND_DAYS_KEYS, send_days
    from app.services.store_settings import set_setting

    channel = {"full": "ml", "full-shopee": "shopee"}.get(tab)
    if channel is None:
        raise HTTPException(404)
    try:
        value = int(days.strip())
    except ValueError:
        value = 0
    if not 1 <= value <= 90:
        flash(request, "Informe um número de dias entre 1 e 90.", "erro")
        return RedirectResponse(f"/estoque-precos/{tab}", status_code=303)
    before = send_days(db, channel)
    set_setting(db, SEND_DAYS_KEYS[channel], value)
    audit.record(db, actor=f"user:{user.id}", event="loja.full_dias", target_type="regra",
                 target_id=SEND_DAYS_KEYS[channel], details={"antes": before, "depois": value})
    db.commit()
    flash(request, f"Pronto: avisa para mandar mais quando o estoque no Full durar menos de {plural(value, 'dia')}.")
    return RedirectResponse(f"/estoque-precos/{tab}", status_code=303)
