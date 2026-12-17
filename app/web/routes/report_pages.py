"""Página Relatórios: prévia do relatório de hoje, destinatários, envio de teste e histórico."""

import logging

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.config import agent_rules
from app.config import get_settings
from app.core import audit
from app.core.db import get_db
from app.core.security import mask_email
from app.core.timeutil import local_today, to_local
from app.models import Agent, Report
from app.models.user import User
from app.notify.email import invalid_recipients, parse_recipients
from app.reports.daily import build_daily, render_html, send_daily
from app.services import exports
from app.services.store_settings import get_setting, set_setting
from app.web.auth import current_user, verify_csrf
from app.web.templating import flash, render

router = APIRouter(prefix="/relatorios")

STATUS = {"enviado": ("Enviado", "ok"), "falhou": ("Falhou", "erro"),
          "sem_destinatario": ("Sem destinatário", "atencao"), "pendente": ("Pendente", "info")}


@router.get("")
def reports_page(request: Request, aba: str = "", db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Duas abas (04/12/2026): relatórios para baixar e o que vai por e-mail."""
    agent = db.scalar(select(Agent).where(Agent.slug == "relatorio"))
    history = [{
        "r": r, "label": STATUS.get(r.status, (r.status, "info")),
        "when": to_local(r.sent_at or r.updated_at).strftime("%d/%m %H:%M"),
        "kind": {"teste": "Teste", "semanal": "Semanal", "mensal": "Mensal"}.get(r.kind, "Diário"),
    } for r in db.scalars(select(Report).order_by(Report.updated_at.desc()).limit(30))]
    return render(request, "reports.html", {
        "recipients": get_setting(db, "report_recipients") or "",
        "email_configured": get_settings().email_configured,
        "ai_configured": bool(get_settings().anthropic_api_key),
        "email_from": get_settings().email_from or get_settings().smtp_user,
        "hour": int(agent_rules(agent)["hora_envio"]) if agent else 19,
        "enabled": bool(agent and agent.enabled),
        "history": history,
        "weekly": _weekly_latest(db),
        "monthly": _monthly_latest(db),
        "export_kinds": exports.KINDS, "export_periods": exports.PERIODS,
        "export_default": exports.parse_period("mes"),
        "aba": "email" if aba == "email" else "baixar",
    }, db=db)


@router.get("/ano")
def year_page(request: Request, ano: int | None = None, mais: str = "valor", canal: str = "", db: Session = Depends(get_db),
              user: User = Depends(current_user)):
    """Relatório do ano (16/12/2026): vendas lidas direto do Mercado Livre e da Shopee."""
    from app.core.db import utcnow
    from app.integrations.mercadolivre.auth import get_ml_account
    from app.integrations.shopee.auth import get_shopee_account
    from app.models.enums import Channel
    from app.services.store_settings import get_setting
    from app.services.year_report import loading, manual_ads, manual_costs, manual_expenses, manual_taxes, year_report
    from app.sync.year_history import BILLING_INFO, BILLING_KEY, error_key

    try:
        this_year = local_today().year
        year = ano if ano in (this_year, this_year - 1) else this_year
        top_by = mais if mais in ("valor", "unidades") else "valor"
        report = year_report(db, year, top_by=top_by)
        canal = canal if canal in (Channel.ML, Channel.SHOPEE) else ""
        months_report = year_report(db, year, channel=canal) if canal else report
        ml, shopee = get_ml_account(db), get_shopee_account(db)
        connected = [ch for ch, acc in ((Channel.ML, ml), (Channel.SHOPEE, shopee)) if acc and acc.access_token_enc]
        return render(request, "year_report.html", {
            "r": report, "years": [this_year, this_year - 1], "connected": connected,
            "is_loading": bool(connected) and loading(report, utcnow(), connected),
            "until": {"ml": report.coverage.ml_until and to_local(report.coverage.ml_until),
                      "shopee": report.coverage.shopee_until and to_local(report.coverage.shopee_until)},
            "errors": {ch: get_setting(db, error_key(year, ch)) for ch in connected},
            "manual": manual_ads(db, year),
            "top_by": top_by,
            "canal": canal, "mr": months_report, "printed_at": to_local(utcnow()),
            "manual_costs": manual_costs(db),
            "manual_exp": manual_expenses(db, year),
            "manual_tax": manual_taxes(db, year),
            "billing": get_setting(db, BILLING_INFO) if Channel.ML in connected else None,
            "billing_error": get_setting(db, BILLING_KEY + "_erro") if Channel.ML in connected else None,
            "aba": "ano",
        }, db=db)
    except Exception as exc:  # noqa: BLE001 - mostra o motivo em vez de "Internal Server Error"
        logging.getLogger("relatorio.ano").exception("Erro ao montar o Relatório do ano")
        db.rollback()
        return render(request, "year_report_error.html", {
            "error": f"{type(exc).__name__}: {str(exc).splitlines()[0][:300] if str(exc) else ''}",
            "missing_table": "no such table" in str(exc) or "does not exist" in str(exc),
            "aba": "ano"}, db=db, status_code=200)


@router.post("/ano/publicidade", dependencies=[Depends(verify_csrf)])
async def save_manual_ads(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Publicidade lançada à mão no Relatório do ano (meses que a API do marketplace não informa)."""
    from app.models.enums import Channel
    from app.services.pricing_calc import parse_money
    from app.services.year_report import manual_ads, manual_key

    form = await request.form()
    this_year = local_today().year
    try:
        year = int(form.get("ano") or this_year)
    except ValueError:
        year = this_year
    if year not in (this_year, this_year - 1):
        year = this_year
    before = manual_ads(db, year)
    after: dict[str, dict[str, int]] = {}
    for channel in (Channel.ML, Channel.SHOPEE):
        for month in range(1, 13):
            cents = parse_money(str(form.get(f"{channel}_{month:02d}") or ""))
            if cents is not None:
                after.setdefault(str(channel), {})[f"{year}-{month:02d}"] = cents
    set_setting(db, manual_key(year), after)
    audit.record(db, actor=f"user:{user.id}", event="relatorio.publicidade_manual", target_type="relatorio",
                 target_id=str(year), details={"antes": before, "depois": after})
    db.commit()
    return RedirectResponse(f"/relatorios/ano?ano={year}#publicidade-manual", status_code=303)


@router.post("/ano/despesas", dependencies=[Depends(verify_csrf)])
async def save_year_expenses(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Despesas de cada mês digitadas no Relatório do ano (substituem o total das Despesas naquele mês)."""
    from app.services.pricing_calc import parse_money
    from app.services.year_report import expenses_key, manual_expenses

    form = await request.form()
    this_year = local_today().year
    try:
        year = int(form.get("ano") or this_year)
    except ValueError:
        year = this_year
    if year not in (this_year, this_year - 1):
        year = this_year
    before = manual_expenses(db, year)
    after = {}
    for month in range(1, 13):
        cents = parse_money(str(form.get(f"despesa_{month:02d}") or ""))
        if cents is not None:
            after[f"{year}-{month:02d}"] = cents
    set_setting(db, expenses_key(year), after)
    audit.record(db, actor=f"user:{user.id}", event="relatorio.despesas_digitadas", target_type="relatorio",
                 target_id=str(year), details={"antes": before, "depois": after})
    db.commit()
    return RedirectResponse(f"/relatorios/ano?ano={year}#despesas-mes", status_code=303)


@router.post("/ano/impostos", dependencies=[Depends(verify_csrf)])
async def save_year_taxes(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Alíquota de imposto de cada mês, em %, digitada no Relatório do ano (substitui a da loja naquele mês)."""
    from app.services.year_report import manual_taxes, taxes_key

    form = await request.form()
    this_year = local_today().year
    try:
        year = int(form.get("ano") or this_year)
    except ValueError:
        year = this_year
    if year not in (this_year, this_year - 1):
        year = this_year
    before = manual_taxes(db, year)
    after = {}
    for month in range(1, 13):
        text = str(form.get(f"imposto_{month:02d}") or "").replace("%", "").strip().replace(".", "").replace(",", ".")
        try:
            pct = round(float(text), 4) if text else None
        except ValueError:
            pct = None
        if pct is not None and 0 <= pct <= 100:
            after[f"{year}-{month:02d}"] = pct
    set_setting(db, taxes_key(year), after)
    audit.record(db, actor=f"user:{user.id}", event="relatorio.impostos_digitados", target_type="relatorio",
                 target_id=str(year), details={"antes": before, "depois": after})
    db.commit()
    return RedirectResponse(f"/relatorios/ano?ano={year}#impostos-mes", status_code=303)


@router.post("/ano/custos", dependencies=[Depends(verify_csrf)])
async def save_year_costs(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Custo digitado no Relatório do ano para itens vendidos sem custo (vale só para o relatório)."""
    from app.services.pricing_calc import parse_money
    from app.services.year_report import MANUAL_COSTS_KEY, manual_costs

    form = await request.form()
    before = manual_costs(db)
    after = dict(before)
    for name, key in form.multi_items():
        if not name.startswith("chave_"):
            continue
        key = str(key)[:80]
        cents = parse_money(str(form.get("custo_" + name[len("chave_"):]) or ""))
        if cents:
            after[key] = cents
        else:
            after.pop(key, None)
    set_setting(db, MANUAL_COSTS_KEY, after)
    changed = {k: [before.get(k), after.get(k)] for k in set(before) | set(after) if before.get(k) != after.get(k)}
    audit.record(db, actor=f"user:{user.id}", event="relatorio.custos_digitados", target_type="relatorio",
                 target_id="ano", details={"mudancas": changed})
    db.commit()
    ano = str(form.get("ano") or "")
    return RedirectResponse(f"/relatorios/ano?ano={ano}#custos-faltando" if ano.isdigit() else "/relatorios/ano#custos-faltando",
                            status_code=303)


@router.get("/baixar")
def download(request: Request, tipo: str = "vendas", periodo: str = "mes", de: str = "", ate: str = "",
             formato: str = "planilha", db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Relatório do período: planilha para o Excel (CSV) ou página para imprimir / salvar em PDF."""
    kind = tipo if tipo in exports.KINDS else "vendas"
    period = exports.parse_period(periodo, de, ate)
    table = exports.build(db, kind, period, float(get_setting(db, "tax_rate_pct") or 0))
    audit.record(db, actor=f"user:{user.id}", event="relatorio.baixado", target_type="relatorio", target_id=kind,
                 details={"periodo": period.label, "formato": formato})
    db.commit()
    if formato == "imprimir":
        return render(request, "report_print.html", {"t": table, "kind": kind,
                                                     "rows": [table.display(r) for r in table.rows],
                                                     "totals": table.display(table.totals) if table.totals else None},
                      db=db)
    filename = f"{kind}-{period.start:%Y%m%d}-a-{period.end:%Y%m%d}.csv"
    return Response(exports.to_csv(table), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@router.get("/previa", response_class=HTMLResponse)
def preview(db: Session = Depends(get_db), user: User = Depends(current_user)):
    """O e-mail de hoje, exatamente como vai chegar (mostrado dentro da página Relatórios)."""
    response = HTMLResponse(render_html(build_daily(db, local_today())))
    # O e-mail usa estilos inline (padrão de e-mail); só esta página libera isso,
    # e só pode ser exibida dentro do próprio painel.
    response.headers["Content-Security-Policy"] = (
        "default-src 'none'; style-src 'unsafe-inline'; img-src data:; frame-ancestors 'self'")
    response.headers["X-Frame-Options"] = "SAMEORIGIN"
    return response


@router.post("/destinatarios", dependencies=[Depends(verify_csrf)])
def save_recipients(request: Request, recipients: str = Form(""), db: Session = Depends(get_db),
                    user: User = Depends(current_user)):
    emails = parse_recipients(recipients)
    bad = invalid_recipients(emails)
    if bad:
        flash(request, "E-mail inválido: " + ", ".join(bad), "erro")
        return RedirectResponse("/relatorios?aba=email", status_code=303)
    if len(emails) > 10:
        flash(request, "Cadastre no máximo 10 e-mails.", "erro")
        return RedirectResponse("/relatorios?aba=email", status_code=303)
    old = [e for e in str(get_setting(db, "report_recipients") or "").split(",") if e.strip()]
    set_setting(db, "report_recipients", ", ".join(emails))
    # Só a quantidade e os e-mails mascarados (dado pessoal não vai inteiro para o histórico).
    audit.record(db, actor=f"user:{user.id}", event="relatorio.destinatarios", details=audit.changes(
        {"destinatarios": [mask_email(e.strip()) for e in old]}, {"destinatarios": [mask_email(e) for e in emails]}))
    db.commit()
    flash(request, f"Destinatários salvos ({len(emails)}).")
    return RedirectResponse("/relatorios?aba=email", status_code=303)


def _weekly_latest(db: Session):
    from app.reports.weekly import latest
    report = latest(db)
    return report.content | {"status": report.status} if report and report.content else None


def _monthly_latest(db: Session):
    from app.reports.monthly import latest
    report = latest(db)
    return report.content | {"status": report.status} if report and report.content else None


@router.post("/mensal", dependencies=[Depends(verify_csrf)])
def monthly_now(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Gera agora o fechamento do mês passado (mostra aqui; o e-mail sai sozinho no dia 1)."""
    from app.reports.monthly import make_monthly
    make_monthly(db, local_today(), triggered_by=f"user:{user.id}", send=False)
    flash(request, "Fechamento do mês passado gerado.")
    return RedirectResponse("/relatorios?aba=email#mensal", status_code=303)


@router.post("/semanal", dependencies=[Depends(verify_csrf)])
def weekly_now(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Gera agora o resumo da semana passada (mostra aqui; o e-mail sai sozinho na segunda)."""
    from app.reports.weekly import make_weekly
    report = make_weekly(db, local_today(), triggered_by=f"user:{user.id}", send=False)
    note = (report.content or {}).get("sem_ia")
    flash(request, "Resumo da semana gerado." + (f" Sem o texto da IA: {note}" if note else ""),
          "erro" if note else "ok")
    return RedirectResponse("/relatorios?aba=email#semanal", status_code=303)


@router.post("/enviar-agora", dependencies=[Depends(verify_csrf)])
def send_now(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Envio de teste: manda o resumo de hoje agora (não conta como o envio das 19h)."""
    report = send_daily(db, local_today(), triggered_by=f"user:{user.id}", test=True)
    if report.status == "enviado":
        flash(request, f"Relatório de teste enviado para {report.sent_to}.")
    else:
        flash(request, f"Não foi enviado: {report.error}", "erro")
    return RedirectResponse("/relatorios?aba=email", status_code=303)
