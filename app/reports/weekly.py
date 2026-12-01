"""Resumo semanal com IA: toda segunda, o que mudou na semana (vai junto do e-mail dos relatórios).

1. Os NÚMEROS saem do banco (mesma conta do Lucro real): esta semana × a anterior, por
   marketplace, produtos que mais subiram/caíram e os vendidos com prejuízo.
2. A IA (tarefa "analise_semanal", ver app/ai/models.py) só escreve o texto a partir desses números
   — sem nome de cliente. Respeita o teto diário de IA e usa o cache (mesmos números = mesmo texto).
3. Fica guardado em ``reports`` (tipo "semanal") e vai por e-mail para quem recebe os relatórios
   (mensagem interna: sai também no modo simulação). Sem IA configurada, vai só com os números.
"""

import hashlib
import json
import logging
from datetime import date, datetime, timedelta
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.agents.config import has_real_data
from app.ai.client import AIClient, AIError, Transport
from app.core import audit
from app.core.db import utcnow
from app.core.money import format_brl, format_pct
from app.core.timeutil import local_day_bounds_utc, local_today, store_tz
from app.models import Report
from app.notify.email import EmailError, send_email
from app.reports.daily import recipients
from app.services.margin_report import margin_report
from app.services.store_settings import get_setting

logger = logging.getLogger("relatorio.semanal")
KIND = "semanal"
SEND_WEEKDAY = 0  # segunda
SEND_HOUR = 8
PROMPT = (Path(__file__).resolve().parent.parent / "ai" / "prompts" / "analise_semanal.md").read_text(encoding="utf-8")
SCHEMA = {
    "type": "object",
    "properties": {
        "resumo": {"type": "string"},
        "destaques": {"type": "array", "items": {"type": "string"}},
        "atencao": {"type": "array", "items": {"type": "string"}},
        "acoes": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["resumo", "destaques", "atencao", "acoes"],
    "additionalProperties": False,
}


def week_bounds(today: date) -> tuple[date, date]:
    """Semana fechada anterior: segunda a domingo."""
    last_monday = today - timedelta(days=today.weekday() + 7)
    return last_monday, last_monday + timedelta(days=6)


def _period(db: Session, first: date, last: date, tax: float, demo: bool):
    start, _ = local_day_bounds_utc(first)
    _, end = local_day_bounds_utc(last)
    return margin_report(db, start, end, tax, demo=demo)


def build_numbers(db: Session, first: date, last: date, *, demo: bool = False) -> dict:
    tax = float(get_setting(db, "tax_rate_pct") or 0)
    now = _period(db, first, last, tax, demo)
    before = _period(db, first - timedelta(days=7), last - timedelta(days=7), tax, demo)

    def totals(r) -> dict:
        t = r.totals
        return {"faturamento": format_brl(t.revenue), "lucro_real": format_brl(t.profit), "pedidos": t.orders,
                "margem": format_pct(t.margin_pct), "_faturamento_cents": t.revenue}

    prev_units = {p.key: p.units for p in before.products}
    changes = sorted(({"produto": p.name, "unidades": p.units, "semana_anterior": prev_units.get(p.key, 0),
                       "diferenca": p.units - prev_units.get(p.key, 0)} for p in now.products),
                     key=lambda x: x["diferenca"])
    now_keys = {p.key for p in now.products}
    stopped = [{"produto": p.name, "unidades": 0, "semana_anterior": p.units, "diferenca": -p.units}
               for p in before.products if p.key not in now_keys and p.units >= 3]
    losses = [{"produto": p.name, "lucro_real": format_brl(p.profit), "unidades": p.units}
              for p in now.products if p.profit < 0][:5]
    return {
        "semana": f"{first:%d/%m} a {last:%d/%m}",
        "esta_semana": totals(now), "semana_anterior": totals(before),
        "por_marketplace": [{"marketplace": c.label, "faturamento": format_brl(c.revenue), "pedidos": c.orders}
                            for c in now.channels],
        "mais_subiram": [c for c in reversed(changes) if c["diferenca"] > 0][:5],
        "mais_cairam": (sorted(stopped, key=lambda x: x["diferenca"]) + [c for c in changes if c["diferenca"] < 0])[:5],
        "com_prejuizo": losses,
        "simulacao": demo,
    }


def analyse(db: Session, numbers: dict, transport: Transport | None = None) -> tuple[dict | None, str | None]:
    """Texto da IA (ou None + motivo, se a IA não estiver disponível)."""
    data = {k: v for k, v in numbers.items() if not k.startswith("_")}
    for key in ("esta_semana", "semana_anterior"):
        data[key] = {k: v for k, v in data[key].items() if not k.startswith("_")}
    text = json.dumps(data, ensure_ascii=False)
    try:
        result = AIClient(db, transport).complete_json(
            task="analise_semanal", agent_slug="relatorio", system=PROMPT, user=text, schema=SCHEMA,
            cache_key_parts=[hashlib.sha256(text.encode()).hexdigest()], max_tokens=1500)
    except AIError as exc:
        logger.info("Resumo semanal sem IA: %s", exc)
        return None, str(exc)
    return {"resumo": str(result.get("resumo") or "")[:800],
            **{k: [str(x)[:300] for x in (result.get(k) or [])[:3]] for k in ("destaques", "atencao", "acoes")}}, None


def render_text(numbers: dict, ai: dict | None) -> str:
    now, before = numbers["esta_semana"], numbers["semana_anterior"]
    lines = [f"Resumo da semana ({numbers['semana']})", "",
             f"Faturamento: {now['faturamento']} (semana anterior: {before['faturamento']})",
             f"Lucro real: {now['lucro_real']} · margem {now['margem']} (antes: {before['margem']})",
             f"Pedidos: {now['pedidos']} (antes: {before['pedidos']})", ""]
    if ai:
        lines += [ai["resumo"], ""]
        for title, key in (("Destaques", "destaques"), ("Atenção", "atencao"), ("O que fazer esta semana", "acoes")):
            if ai[key]:
                lines += [title + ":"] + [f"- {x}" for x in ai[key]] + [""]
    return "\n".join(lines)


def render_html(numbers: dict, ai: dict | None) -> str:
    from html import escape
    text = render_text(numbers, ai)
    body = "".join(f"<p style=\"margin:0 0 6px;font:14px Segoe UI,Arial,sans-serif;color:#1E2B3A\">{escape(line)}</p>"
                   if line else "<br>" for line in text.splitlines())
    return f"<div style=\"max-width:640px;margin:0 auto;padding:20px\">{body}</div>"


def make_weekly(db: Session, today: date, *, triggered_by: str = "system", send: bool = True,
                transport: Transport | None = None) -> Report:
    first, last = week_bounds(today)
    demo = not has_real_data(db)
    numbers = build_numbers(db, first, last, demo=demo)
    ai, ai_note = analyse(db, numbers, transport)
    report = db.scalar(select(Report).where(Report.kind == KIND, Report.period_start == first))
    if report is None:
        report = Report(kind=KIND, period_start=first, period_end=last, status="pendente")
        db.add(report)
    report.content = {"numeros": numbers, "analise": ai, "sem_ia": ai_note}
    report.triggered_by = triggered_by
    to = recipients(db) if send else []
    if not send:
        report.status = report.status if report.status == "enviado" else "gerado"
    elif not to:
        report.status, report.error = "sem_destinatario", "Nenhum destinatário cadastrado."
    else:
        subject = ("[SIMULAÇÃO] " if demo else "") + f"Resumo da semana {numbers['semana']}: " \
                  f"{numbers['esta_semana']['faturamento']}"
        try:
            send_email(to, subject, render_text(numbers, ai), render_html(numbers, ai))
            report.status, report.error, report.sent_at = "enviado", None, utcnow()
        except EmailError as exc:
            report.status, report.error = "falhou", str(exc)
        report.sent_to = ", ".join(to)
    audit.record(db, actor=triggered_by, event=f"relatorio.semanal_{report.status}", target_type="relatorio",
                 target_id=f"{KIND}:{first.isoformat()}", details={"para": report.sent_to, "erro": report.error})
    db.commit()
    return report


def latest(db: Session) -> Report | None:
    return db.scalar(select(Report).where(Report.kind == KIND).order_by(Report.period_start.desc()))


def run_weekly_report(session_factory: sessionmaker[Session], *, now_local: datetime | None = None) -> Report | None:
    """Chamado pelo worker: na segunda, a partir das 8h, gera e envia (uma vez por semana)."""
    now_local = now_local or datetime.now(store_tz())
    if now_local.weekday() != SEND_WEEKDAY or now_local.hour < SEND_HOUR:
        return None
    with session_factory() as db:
        if not has_real_data(db):
            return None
        from app.models import Agent
        agent = db.scalar(select(Agent).where(Agent.slug == "relatorio"))
        if agent is None or not agent.enabled:  # vai junto com os relatórios: segue a chave do Relatório diário
            return None
        first, _ = week_bounds(now_local.date())
        done = db.scalar(select(Report).where(Report.kind == KIND, Report.period_start == first))
        if done is not None and done.status in ("enviado", "sem_destinatario"):
            return None
        if done is not None and done.status == "falhou" and utcnow() - done.updated_at < timedelta(minutes=30):
            return None
        return make_weekly(db, now_local.date())
