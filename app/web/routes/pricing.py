"""Precificação: correção de preço (plano semanal até a margem desejada), calculadora "Saia do
Prejuízo" (criada pelo dono) e tabela de taxas.

A calculadora roda no navegador (app/web/static/js/calculadora.js): só faz
contas, nada é salvo nem alterado em lugar nenhum. Mudar preço de anúncio
continua sendo pelo agente de Preços ou por Preços em massa, sempre com
aprovação. A tabela de taxas da Shopee/TikTok é editável em /precificacao/taxas.
"""

import copy

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from app.core import audit
from app.core.db import get_db
from app.models.user import User
from app.services.marketplace_fees import CHECKED, ORDER, SOURCES, load_fees, save_fees
from app.services.pricing_calc import parse_money, parse_percent
from app.services.store_settings import get_setting
from app.web.auth import current_user, verify_csrf
from app.web.templating import flash, render

router = APIRouter(prefix="/precificacao")

# Valores iniciais da calculadora (os mesmos da versão original do dono).
DEFAULTS = {"custo": "45,00", "tarifa": "16", "fixa": "6,00", "ads": "0", "imposto": "6", "outros": "3,50",
            "margem": "20", "markup": "40", "atual": "89,90", "desconto": "0"}


def _fmt_money(cents: int | None) -> str:
    return "" if cents is None else f"{cents / 100:.2f}".replace(".", ",")


def _fmt_pct(value: float | None) -> str:
    if value is None:
        return ""
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return text.replace(".", ",")


PAGE_SIZE = 60


@router.get("")
def price_fix_page(request: Request, mostrar: str = "abaixo", ordenar: str = "longe", canal: str = "",
                   busca: str = "", pagina: int = 1, db: Session = Depends(get_db),
                   user: User = Depends(current_user)):
    """Correção de preço: quanto falta para a margem desejada e o plano semanal de cada anúncio."""
    from app.agents.config import has_real_data
    from app.core.timeutil import local_today
    from app.services import price_fix as pf

    target, ending_90 = pf.get_target(db), pf.get_ending_90(db)
    rows = pf.build(db, target_pct=target, ending_90=ending_90, demo=not has_real_data(db))
    mostrar = mostrar if mostrar in pf.SHOWS else "abaixo"
    ordenar = ordenar if ordenar in pf.SORTS else "longe"
    shown = pf.filter_and_sort(rows, show=mostrar, sort=ordenar, channel=canal, q=busca.strip()[:80])
    pages = max(1, -(-len(shown) // PAGE_SIZE))
    pagina = min(max(1, pagina), pages)
    return render(request, "price_fix.html", {
        "rows": shown[(pagina - 1) * PAGE_SIZE: pagina * PAGE_SIZE], "total": len(shown), "page": pagina,
        "pages": pages, "target": target, "ending_90": ending_90, "ads_pct": pf.get_ads_pct(db), "mostrar": mostrar, "ordenar": ordenar,
        "canal": canal, "busca": busca, "shows": pf.SHOWS, "sorts": pf.SORTS, "weekly_pct": pf.WEEKLY_PCT,
        "summary": {
            "abaixo": sum(1 for r in rows if r.below), "acima": sum(1 for r in rows if r.ideal_cents and not r.below),
            "sem_custo": sum(1 for r in rows if r.margin_pct is None),
            "semana_total": sum(1 for r in rows if r.this_week or r.done_this_week),
            "semana_feitos": sum(1 for r in rows if r.done_this_week),
            "max_semanas": max((r.weeks for r in rows), default=0),
        },
        "monday": pf.monday(local_today()), "query": request.url.query,
    }, db=db)


@router.post("/correcao/margem", dependencies=[Depends(verify_csrf)])
def save_target(request: Request, margem: str = Form(""), final90: str = Form(""), ads: str = Form(""),
                db: Session = Depends(get_db), user: User = Depends(current_user)):
    from app.services import price_fix as pf

    value = parse_percent(margem)
    ads_value = parse_percent(ads) if ads.strip() else 0.0
    if value is None or not 0 <= value < 90:
        flash(request, "Informe a margem desejada em % (ex.: 20).", "erro")
        return RedirectResponse("/precificacao", status_code=303)
    if ads_value is None or not 0 <= ads_value <= 60:
        flash(request, "Publicidade: informe um % entre 0 e 60 (ex.: 5).", "erro")
        return RedirectResponse("/precificacao", status_code=303)
    before = (pf.get_target(db), pf.get_ending_90(db), pf.get_ads_pct(db))
    pf.save_options(db, value, final90 == "1", ads_value)
    audit.record(db, actor=f"user:{user.id}", event="precificacao.margem_alvo",
                 details={"antes": {"margem": before[0], "final_90": before[1], "publicidade": before[2]},
                          "depois": {"margem": value, "final_90": final90 == "1", "publicidade": ads_value}})
    db.commit()
    flash(request, f"Margem desejada: {_fmt_pct(value)}% · publicidade: {_fmt_pct(ads_value) or '0'}%. O plano foi refeito.")
    return RedirectResponse("/precificacao", status_code=303)


@router.post("/correcao/{listing_id}", dependencies=[Depends(verify_csrf)])
def check_step(listing_id: int, request: Request, preco: int = Form(0), desfazer: int = Form(0), volta: str = Form(""),
               db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Caixinha de um passo: marcada = a pessoa já mudou o preço no marketplace para esse valor."""
    from app.models import Listing, PriceFix
    from app.services import price_fix as pf

    listing = db.get(Listing, listing_id)
    if listing is not None:
        if desfazer:
            fix = db.get(PriceFix, desfazer)
            if fix is not None and fix.listing_id == listing.id:
                audit.record(db, actor=f"user:{user.id}", event="precificacao.passo_desmarcado",
                             target_type="anuncio", target_id=listing.id,
                             details={"anuncio": listing.item_id, "preco": _fmt_money(fix.target_cents)})
                pf.unmark(db, fix)
        elif preco > 0:
            pf.mark_done(db, listing, preco, user.id)
            audit.record(db, actor=f"user:{user.id}", event="precificacao.passo_feito", target_type="anuncio",
                         target_id=listing.id, details={"anuncio": listing.item_id, "preco": _fmt_money(preco)})
        db.commit()
    back = "/precificacao" + (("?" + volta) if volta and not volta.startswith(("/", "http")) else "")
    return RedirectResponse(back + f"#a{listing_id}", status_code=303)


@router.get("/promocoes")
def promotions_page(request: Request, aba: str = "convites", db: Session = Depends(get_db),
                    user: User = Depends(current_user)):
    """Promoções do Mercado Livre: margem no preço da promoção, antes de aceitar no ML. Só leitura."""
    from app.agents.config import has_real_data
    from app.services import promotions as pr

    aba = aba if aba in dict(pr.TABS) else "convites"
    view = pr.promotions_view(db, tab=aba, demo=not has_real_data(db))
    return render(request, "promotions.html", {"v": view, "aba": aba, "tabs": pr.TABS, "verdicts": pr.VERDICTS},
                  db=db)


@router.get("/impostos")
def taxes_page(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Imposto por estado: a % de imposto para cada estado do comprador e a média para a Precificação."""
    from app.agents.config import has_real_data
    from app.services import state_taxes as st

    view = st.tax_view(db, demo=not has_real_data(db))
    current = float(get_setting(db, "tax_rate_pct") or 0)
    return render(request, "state_taxes.html", {
        "v": view, "regimes": st.REGIMES, "ufs": sorted(st.RATES), "names": st.NAMES, "source": st.SOURCE,
        "current_tax": current, "fmt_pct": _fmt_pct, "min_invoices": st.MIN_INVOICES}, db=db)


# Páginas para onde os formulários de imposto podem voltar (lista fixa: sem redirecionamento aberto).
TAX_BACK = ("/precificacao/impostos", "/margem/estados")


def _tax_back(form) -> str:
    back = str(form.get("voltar") or "")
    return back if back in TAX_BACK else TAX_BACK[0]


@router.post("/impostos", dependencies=[Depends(verify_csrf)])
async def taxes_save(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    from app.services import state_taxes as st

    form = await request.form()
    cfg = st.load_config(db)
    before = st.TaxConfig(**vars(cfg))
    regime = str(form.get("regime") or "")
    cfg.regime = regime if regime in dict(st.REGIMES) else cfg.regime
    origin = str(form.get("origem") or "").upper()
    cfg.origin = origin if origin in st.RATES else ""
    cfg.benefit = form.get("beneficio") == "1"
    cfg.benefit_inter = max(0.0, parse_percent(str(form.get("carga_inter") or "")) or 0.0)
    intra = parse_percent(str(form.get("carga_intra") or ""))
    cfg.benefit_intra = max(0.0, intra) if intra is not None else None
    pis = parse_percent(str(form.get("pis_cofins") or ""))
    cfg.pis_cofins = max(0.0, pis) if pis is not None else st.PIS_COFINS_DEFAULT[cfg.regime]
    cfg.imported = form.get("importado") == "1"
    if "cnpj" in form:
        cfg.cnpj = st.format_cnpj(str(form.get("cnpj") or ""))
    back = _tax_back(form)
    if form.get("tabela") != "1":  # formulário curto (Vendas por estado): mantém os ajustes da tabela
        st.save_config(db, cfg)
        audit.record(db, actor=f"user:{user.id}", event="precificacao.imposto_estado",
                     details={"antes": {k: v for k, v in vars(before).items() if k != "rates"},
                              "depois": {k: v for k, v in vars(cfg).items() if k != "rates"}})
        db.commit()
        flash(request, "Dados da empresa salvos. O imposto de cada estado foi recalculado.")
        return RedirectResponse(back, status_code=303)
    rates = {}
    for uf, (internal, fcp) in st.RATES.items():
        new_internal = parse_percent(str(form.get(f"interna_{uf}") or ""))
        new_fcp = parse_percent(str(form.get(f"fcp_{uf}") or ""))
        pair = [new_internal if new_internal is not None else internal, new_fcp if new_fcp is not None else fcp]
        if (pair[0], pair[1]) != (internal, fcp):
            rates[uf] = pair
    cfg.rates = rates
    st.save_config(db, cfg)
    audit.record(db, actor=f"user:{user.id}", event="precificacao.imposto_estado",
                 details={"antes": {k: v for k, v in vars(before).items() if k != "rates"},
                          "depois": {k: v for k, v in vars(cfg).items() if k != "rates"},
                          "ajustes_tabela": sorted(rates)})
    db.commit()
    flash(request, "Regras de imposto salvas.")
    return RedirectResponse(back, status_code=303)


@router.post("/impostos/usar", dependencies=[Depends(verify_csrf)])
async def taxes_use(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Grava a média ponderada como alíquota de impostos da loja (usada no lucro e na precificação)."""
    from app.agents.config import has_real_data
    from app.services import state_taxes as st
    from app.services.store_settings import set_setting

    back = _tax_back(await request.form())
    view = st.tax_view(db, demo=not has_real_data(db))
    if view.average is None:
        flash(request, "Ainda não há vendas com estado para calcular a média.", "erro")
        return RedirectResponse(back, status_code=303)
    before = float(get_setting(db, "tax_rate_pct") or 0)
    value = round(view.average, 2)
    set_setting(db, "tax_rate_pct", value)
    set_setting(db, "tax_rate_is_demo", not has_real_data(db))
    audit.record(db, actor=f"user:{user.id}", event="loja.imposto", target_type="regra", target_id="tax_rate_pct",
                 details={"antes": before, "depois": value, "origem": "imposto_por_estado"})
    db.commit()
    flash(request, f"Pronto: a alíquota de impostos da loja agora é {_fmt_pct(value)}%.")
    return RedirectResponse(back, status_code=303)


@router.get("/calculadora")
def calculator(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    values = dict(DEFAULTS)
    # Imposto: começa com a alíquota da loja (Contas conectadas), se já foi informada.
    tax = float(get_setting(db, "tax_rate_pct") or 0)
    if tax > 0:
        values["imposto"] = _fmt_pct(tax)
    return render(request, "pricing.html", {"v": values}, db=db)


@router.get("/taxas")
def fees_page(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    return render(request, "pricing_fees.html", {"fees": load_fees(db), "order": ORDER, "sources": SOURCES,
                                                 "checked": CHECKED, "fmt_money": _fmt_money, "fmt_pct": _fmt_pct},
                  db=db)


@router.post("/taxas", dependencies=[Depends(verify_csrf)])
async def save_fees_page(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Salva a tabela de taxas (Shopee/TikTok por faixa; % de reserva do Mercado Livre)."""
    form = await request.form()
    fees = load_fees(db)
    before = copy.deepcopy(fees)
    errors = []
    for key in ("shopee", "tiktok"):
        bands = []
        for i in range(6):
            pct = parse_percent(form.get(f"{key}_pct{i}"))
            if pct is None:
                continue
            max_cents = parse_money(form.get(f"{key}_max{i}"))
            bands.append({"max": max_cents, "pct": pct, "fixed": parse_money(form.get(f"{key}_fixed{i}")) or 0})
        if not bands or sum(1 for b in bands if b["max"] is None) != 1:
            errors.append(f"{fees[key]['name']}: preencha as faixas e deixe só a última sem valor máximo.")
            continue
        fees[key]["bands"] = bands
        fees[key]["return_fee"] = parse_money(form.get(f"{key}_return")) or 0
    for key in ("ml_classico", "ml_premium"):
        pct = parse_percent(form.get(f"{key}_fallback"))
        if pct is not None:
            fees[key]["fallback_pct"] = pct
    if errors:
        for e in errors:
            flash(request, e, "erro")
        return RedirectResponse("/precificacao/taxas", status_code=303)
    save_fees(db, fees)
    audit.record(db, actor=f"user:{user.id}", event="precificacao.taxas_alteradas",
                 details=audit.changes(before, fees))
    db.commit()
    flash(request, "Tabela de taxas salva.")
    return RedirectResponse("/precificacao/taxas", status_code=303)
