"""Fechamento do mês por e-mail (dica 11 do dono, 04/12/2026).

No dia 1, a partir das 8h, um resumo do mês que acabou vai para quem recebe os relatórios:
faturamento, lucro real, pedidos e margem (× mês anterior), o DRE do mês (com as despesas),
por marketplace, os campeões de lucro e os produtos que deram prejuízo. Só números do banco
(mesmas contas do Lucro real e do DRE), sem IA. É mensagem interna: sai também no modo simulação,
fica em ``reports`` (tipo "mensal") e no ``audit_log``. Segue a chave do Relatório diário.
"""

import logging
from datetime import date, datetime, timedelta
from html import escape

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.agents.config import has_real_data
from app.core import audit
from app.core.db import utcnow
from app.core.money import format_brl, format_pct
from app.core.text import plural
from app.core.timeutil import local_day_bounds_utc, store_tz
from app.models import Report
from app.notify.email import EmailError, send_email
from app.reports.daily import recipients
from app.services.dre import add_months, category_label, month_dre, month_label, month_start
from app.services.margin_report import margin_report
from app.services.store_settings import get_setting

logger = logging.getLogger("relatorio.mensal")
KIND = "mensal"
SEND_DAY = 1
SEND_HOUR = 8
TOP = 5


def _report(db: Session, first: date, tax: float, demo: bool):
    start = local_day_bounds_utc(first)[0]
    end = local_day_bounds_utc(add_months(first, 1))[0]
    return margin_report(db, start, end, tax, demo=demo)


def _diff(now: int, before: int) -> str:
    if not before:
        return ""
    pct = (now - before) / abs(before) * 100
    return f"{'+' if pct >= 0 else '−'}{format_pct(abs(pct), 0)}"


def build_numbers(db: Session, month: date, *, demo: bool = False) -> dict:
    first = month_start(month)
    tax = float(get_setting(db, "tax_rate_pct") or 0)
    now = _report(db, first, tax, demo)
    before = _report(db, add_months(first, -1), tax, demo)
    dre = month_dre(db, first)
    t, b = now.totals, before.totals
    valid = [p for p in now.products if not p.missing_cost]
    return {
        "mes": month_label(first),
        "mes_anterior": month_label(add_months(first, -1)),
        "faturamento": format_brl(t.revenue), "faturamento_antes": format_brl(b.revenue),
        "faturamento_var": _diff(t.revenue, b.revenue),
        "lucro_real": format_brl(t.profit), "lucro_antes": format_brl(b.profit), "lucro_var": _diff(t.profit, b.profit),
        "pedidos": t.orders, "pedidos_antes": b.orders,
        "margem": format_pct(t.margin_pct), "margem_antes": format_pct(b.margin_pct),
        "ticket": format_brl(t.revenue // t.orders) if t.orders else "—",
        "dre": {
            "receita_liquida": format_brl(dre.net_revenue),
            "lucro_bruto": format_brl(dre.gross_profit),
            "despesas": [(category_label(k), format_brl(v)) for k, v in sorted(dre.expenses.items(), key=lambda kv: -kv[1])],
            "despesas_total": format_brl(dre.total_expenses),
            "lucro_liquido": format_brl(dre.net_profit),
            "lucro_liquido_cents": dre.net_profit,
        },
        "por_marketplace": [(c.label, format_brl(c.revenue), c.orders) for c in now.channels if c.orders],
        "campeoes": [(p.name, format_brl(p.profit), p.units) for p in
                     sorted((p for p in valid if p.profit > 0), key=lambda p: -p.profit)[:TOP]],
        "prejuizo": [(p.name, format_brl(p.profit), p.units) for p in
                     sorted((p for p in valid if p.profit < 0), key=lambda p: p.profit)[:TOP]],
        "sem_custo": now.products_missing_cost,
        "simulacao": demo,
    }


def render_text(n: dict) -> str:
    var = lambda v: f" ({v})" if v else ""  # noqa: E731
    lines = [f"Fechamento de {n['mes']}", "",
             f"Faturamento: {n['faturamento']}{var(n['faturamento_var'])} · {n['mes_anterior']}: {n['faturamento_antes']}",
             f"Lucro real: {n['lucro_real']}{var(n['lucro_var'])} · {n['mes_anterior']}: {n['lucro_antes']}",
             f"Pedidos: {n['pedidos']} (antes: {n['pedidos_antes']}) · ticket médio {n['ticket']}",
             f"Margem: {n['margem']} (antes: {n['margem_antes']})", "",
             "DRE do mês:",
             f"- Receita líquida (depois de taxas, frete e impostos): {n['dre']['receita_liquida']}",
             f"- Lucro bruto (depois do custo dos produtos): {n['dre']['lucro_bruto']}",
             f"- Despesas do mês: {n['dre']['despesas_total']}"]
    lines += [f"  · {name}: {value}" for name, value in n["dre"]["despesas"]]
    word = "Lucro líquido" if n["dre"]["lucro_liquido_cents"] >= 0 else "Prejuízo do mês"
    lines += [f"- {word}: {n['dre']['lucro_liquido']}", ""]
    if n["por_marketplace"]:
        lines += ["Por marketplace:"] + [f"- {name}: {value} ({plural(orders, 'pedido')})"
                                         for name, value, orders in n["por_marketplace"]] + [""]
    if n["campeoes"]:
        lines += ["Campeões de lucro:"] + [f"- {name}: {value} ({plural(units, 'unidade')})"
                                           for name, value, units in n["campeoes"]] + [""]
    if n["prejuizo"]:
        lines += ["Deram prejuízo (revise preço, custo ou frete):"] + [
            f"- {name}: {value} ({plural(units, 'unidade')})" for name, value, units in n["prejuizo"]] + [""]
    if n["sem_custo"]:
        lines += [f"Atenção: {plural(n['sem_custo'], 'produto vendido')} sem custo no Olist; o lucro deles não entrou certo.", ""]
    return "\n".join(lines)


def render_html(n: dict) -> str:
    body = "".join(f"<p style=\"margin:0 0 6px;font:14px Segoe UI,Arial,sans-serif;color:#1E2B3A\">{escape(line)}</p>"
                   if line else "<br>" for line in render_text(n).splitlines())
    return f"<div style=\"max-width:640px;margin:0 auto;padding:20px\">{body}</div>"


def previous_month(today: date) -> date:
    return add_months(month_start(today), -1)


def make_monthly(db: Session, today: date, *, triggered_by: str = "system", send: bool = True) -> Report:
    first = previous_month(today)
    last = add_months(first, 1) - timedelta(days=1)
    demo = not has_real_data(db)
    numbers = build_numbers(db, first, demo=demo)
    report = db.scalar(select(Report).where(Report.kind == KIND, Report.period_start == first))
    if report is None:
        report = Report(kind=KIND, period_start=first, period_end=last, status="pendente")
        db.add(report)
    report.content = {"numeros": numbers}
    report.triggered_by = triggered_by
    to = recipients(db) if send else []
    if not send:
        report.status = report.status if report.status == "enviado" else "gerado"
    elif not to:
        report.status, report.error = "sem_destinatario", "Nenhum destinatário cadastrado."
    else:
        subject = ("[SIMULAÇÃO] " if demo else "") + f"Fechamento de {numbers['mes']}: {numbers['faturamento']}, " \
                  f"lucro real {numbers['lucro_real']}"
        try:
            send_email(to, subject, render_text(numbers), render_html(numbers))
            report.status, report.error, report.sent_at = "enviado", None, utcnow()
        except EmailError as exc:
            report.status, report.error = "falhou", str(exc)
        report.sent_to = ", ".join(to)
    audit.record(db, actor=triggered_by, event=f"relatorio.mensal_{report.status}", target_type="relatorio",
                 target_id=f"{KIND}:{first.isoformat()}", details={"para": report.sent_to, "erro": report.error})
    db.commit()
    return report


def latest(db: Session) -> Report | None:
    return db.scalar(select(Report).where(Report.kind == KIND).order_by(Report.period_start.desc()))


def run_monthly_report(session_factory: sessionmaker[Session], *, now_local: datetime | None = None) -> Report | None:
    """Chamado pelo worker: no dia 1, a partir das 8h, gera e envia (uma vez por mês)."""
    now_local = now_local or datetime.now(store_tz())
    if now_local.day != SEND_DAY or now_local.hour < SEND_HOUR:
        return None
    with session_factory() as db:
        if not has_real_data(db):
            return None
        from app.models import Agent
        agent = db.scalar(select(Agent).where(Agent.slug == "relatorio"))
        if agent is None or not agent.enabled:  # segue a chave do Relatório diário
            return None
        done = db.scalar(select(Report).where(Report.kind == KIND, Report.period_start == previous_month(now_local.date())))
        if done is not None and done.status in ("enviado", "sem_destinatario"):
            return None
        if done is not None and done.status == "falhou" and utcnow() - done.updated_at < timedelta(minutes=30):
            return None
        return make_monthly(db, now_local.date())
