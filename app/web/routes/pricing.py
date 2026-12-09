"""Precificação: correção de preço (plano semanal até a margem desejada), calculadora "Saia do
Prejuízo" (criada pelo dono) e tabela de taxas.

A calculadora roda no navegador (app/web/static/js/calculadora.js): só faz
contas, nada é salvo nem alterado em lugar nenhum. Mudar preço de anúncio
continua sendo pelo agente de Preços ou por Preços em massa, sempre com
aprovação. A tabela de taxas da Shopee/TikTok é editável em /precificacao/taxas.
"""

import copy

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import audit
from app.core.db import get_db
from app.core.text import plural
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


@router.get("/correcao/lista-ml")
def ml_price_list_download(db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Planilha do Mercado Livre para corrigir à mão: quem sobe de preço e quem ganha desconto (só leitura)."""
    from app.agents.config import has_real_data
    from app.core.timeutil import local_today
    from app.services import price_fix as pf
    from app.services.shopee_sheets import simple_xlsx

    rows = pf.build(db, target_pct=pf.get_target(db), ending_90=pf.get_ending_90(db), demo=not has_real_data(db))
    data = pf.ml_price_list(rows)
    audit.record(db, actor=f"user:{user.id}", event="precificacao.lista_ml_baixada", target_type="precificacao",
                 target_id="lista-ml", details={"linhas": len(data)})
    db.commit()
    name = f"mercado-livre-precos-{local_today().isoformat()}.xlsx"
    return Response(simple_xlsx(pf.ML_LIST_HEADER, data),
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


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


@router.get("/concorrentes")
def competitors_page(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Concorrentes de olho: preço de anúncios de outras lojas no ML x o meu (só leitura)."""
    from app.agents.config import has_real_data
    from app.models import Product
    from app.services.competitors import competitors_view
    from sqlalchemy import select

    view = competitors_view(db, demo=not has_real_data(db))
    products = db.execute(select(Product.id, Product.sku, Product.name).order_by(Product.name)).all()
    return render(request, "competitors.html", {"v": view, "products": products, "fmt_pct": _fmt_pct}, db=db)


@router.post("/concorrentes", dependencies=[Depends(verify_csrf)])
def competitors_add(request: Request, link: str = Form(""), sku: str = Form(""), db: Session = Depends(get_db),
                    user: User = Depends(current_user)):
    from sqlalchemy import func, select

    from app.agents.config import has_real_data
    from app.models import CompetitorWatch, Product
    from app.sync.ml_competitors import MAX_WATCHES, parse_item_id

    item_id = parse_item_id(link)
    if not item_id:
        flash(request, "Não reconheci o anúncio. Cole o link de um anúncio do Mercado Livre (com MLB-… no "
                       "endereço). Link de catálogo (/p/MLB…) não serve: abra a oferta do vendedor.", "erro")
        return RedirectResponse("/precificacao/concorrentes", status_code=303)
    demo = not has_real_data(db)
    if db.scalar(select(func.count()).select_from(CompetitorWatch)) >= MAX_WATCHES:
        flash(request, f"Limite de {MAX_WATCHES} concorrentes. Remova algum antes de adicionar outro.", "erro")
        return RedirectResponse("/precificacao/concorrentes", status_code=303)
    if db.scalar(select(CompetitorWatch).where(CompetitorWatch.item_id == item_id)):
        flash(request, "Esse anúncio já está na lista.")
        return RedirectResponse("/precificacao/concorrentes", status_code=303)
    product = db.scalar(select(Product).where(Product.sku == sku.strip())) if sku.strip() else None
    watch = CompetitorWatch(item_id=item_id, product_id=product.id if product else None, is_demo=demo)
    db.add(watch)
    db.flush()
    audit.record(db, actor=f"user:{user.id}", event="precificacao.concorrente_adicionado",
                 target_type="concorrente", target_id=item_id, details={"sku": product.sku if product else None})
    db.commit()
    flash(request, f"{item_id} adicionado. O painel lê o anúncio na próxima leitura do Mercado Livre "
                   "(alguns minutos)." if not demo else f"{item_id} adicionado (simulação: não lê o anúncio).")
    return RedirectResponse("/precificacao/concorrentes", status_code=303)


@router.post("/concorrentes/{watch_id}/remover", dependencies=[Depends(verify_csrf)])
def competitors_remove(watch_id: int, request: Request, db: Session = Depends(get_db),
                       user: User = Depends(current_user)):
    from app.models import CompetitorWatch

    watch = db.get(CompetitorWatch, watch_id)
    if watch:
        audit.record(db, actor=f"user:{user.id}", event="precificacao.concorrente_removido",
                     target_type="concorrente", target_id=watch.item_id)
        db.delete(watch)
        db.commit()
        flash(request, "Concorrente removido da lista.")
    return RedirectResponse("/precificacao/concorrentes", status_code=303)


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


# --- Catálogo do Mercado Livre (preço para ganhar) ---------------------------------------

@router.get("/catalogo")
def catalog_page(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Disputa do catálogo: quem ganha, o preço para ganhar e a minha margem nesse preço."""
    from app.agents.config import has_real_data
    from app.services.catalog import BOOST_STATUS, VISITS, catalog_view, reason_text

    view = catalog_view(db, demo=not has_real_data(db))
    return render(request, "catalog.html", {"v": view, "fmt_pct": _fmt_pct, "visits": VISITS,
                                            "reason_text": reason_text, "boost_status": BOOST_STATUS}, db=db)


@router.post("/catalogo/{row_id}/propor", dependencies=[Depends(verify_csrf)])
def catalog_propose(request: Request, row_id: int, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Cria a Ação proposta de mudar o preço para o "preço para ganhar" (aprovação em Estoque e preços)."""
    from sqlalchemy import select

    from app.core import actions
    from app.models import Action, CatalogCompetition
    from app.models.enums import ActionStatus, ActionType, Channel
    from app.services.catalog import catalog_view

    row = next((r for r in catalog_view(db, demo=False).rows if r.c.id == row_id), None)
    if row is None or row.can_propose:
        flash(request, f"Não dá para propor este preço: {row.can_propose if row else 'anúncio não encontrado'}.", "erro")
        return RedirectResponse("/precificacao/catalogo", status_code=303)
    for old in db.scalars(select(Action).where(Action.type == ActionType.UPDATE_PRICE, Action.target_id == str(row.ref.id),
                                               Action.status.in_([ActionStatus.PENDING, ActionStatus.FAILED]))):
        actions.reject(db, old, actor=f"user:{user.id}", reason="Substituída pelo preço para ganhar o catálogo")
    c: CatalogCompetition = row.c
    actions.propose(db, agent_slug=None, type=ActionType.UPDATE_PRICE, channel=Channel.ML, target_type="anuncio",
                    target_id=row.ref.id, topic="catalogo",
                    payload={"price_cents": c.price_to_win_cents, "old_cents": row.ref.current_cents, "item_id": c.item_id},
                    reason="Preço para ganhar o catálogo do Mercado Livre.")
    db.commit()
    flash(request, "Proposta criada. Aprove em Estoque e preços para mudar o preço no Mercado Livre.")
    return RedirectResponse("/precificacao/catalogo", status_code=303)


# --- Entrar / sair de promoções do ML (Ação proposta, aprovada nesta tela) ----------------

PROMO_URL = "/precificacao/promocoes"


@router.post("/promocoes/{row_id}/propor", dependencies=[Depends(verify_csrf)])
def promotion_propose(request: Request, row_id: int, op: str = Form(...), preco: str = Form(""),
                      aba: str = Form("convites"), db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Cria a proposta de entrar (com o preço, na tradicional) ou sair de uma campanha."""
    from app.core import actions
    from app.core.money import format_brl
    from app.models import Action, Promotion, PromotionItem
    from app.models.enums import ActionStatus, ActionType, Channel
    from app.services.promotions import ACTIONABLE

    back = f"{PROMO_URL}?aba={aba if aba in ('convites', 'participando', 'todos') else 'convites'}"
    item = db.get(PromotionItem, row_id)
    promo = db.scalar(select(Promotion).where(Promotion.external_id == item.promotion_id)) if item else None
    if item is None or promo is None or promo.type not in ACTIONABLE or op not in ("entrar", "sair"):
        flash(request, "Promoção não encontrada ou de um tipo que o painel ainda não altera.", "erro")
        return RedirectResponse(back, status_code=303)
    if (op == "entrar") != (item.status == "candidate"):
        flash(request, "A situação do anúncio nesta promoção mudou. Confira a lista.", "erro")
        return RedirectResponse(back, status_code=303)
    price = None
    if op == "entrar" and promo.type == "DEAL":
        price = parse_money(preco)
        if not price or price <= 0:
            flash(request, "Informe o preço na promoção (ex.: 89,90).", "erro")
            return RedirectResponse(back, status_code=303)
        low, high = item.min_cents, item.max_cents
        if (low and price < low) or (high and price > high):
            flash(request, f"O Mercado Livre só aceita entre {format_brl(low or 0)} e {format_brl(high or 0)} nesta campanha.",
                  "erro")
            return RedirectResponse(back, status_code=303)
    for old in db.scalars(select(Action).where(Action.type == ActionType.PROMOTION,
                                               Action.status.in_([ActionStatus.PENDING, ActionStatus.FAILED]))):
        if old.payload.get("promotion_id") == item.promotion_id and old.payload.get("item_id") == item.item_id:
            actions.reject(db, old, actor=f"user:{user.id}", reason="Substituída por outra proposta")
    actions.propose(db, agent_slug=None, type=ActionType.PROMOTION, channel=Channel.ML, target_type="promocao",
                    target_id=item.id, topic=op,
                    payload={"op": op, "item_id": item.item_id, "promotion_id": item.promotion_id,
                             "promotion_type": promo.type, "price_cents": price, "offer_id": item.offer_id},
                    reason=(f"Entrar em {promo.name or promo.external_id}" + (f" por {format_brl(price)}" if price else "")
                            if op == "entrar" else f"Sair de {promo.name or promo.external_id}"))
    db.commit()
    flash(request, "Proposta criada. Confira e aprove logo abaixo do anúncio.")
    return RedirectResponse(back, status_code=303)


@router.post("/promocoes/acao/{action_id}/{decisao}", dependencies=[Depends(verify_csrf)])
def promotion_decide(request: Request, action_id: int, decisao: str, aba: str = Form("convites"),
                     db: Session = Depends(get_db), user: User = Depends(current_user)):
    from app.core import actions
    from app.models import Action
    from app.models.enums import ActionStatus, ActionType

    back = f"{PROMO_URL}?aba={aba if aba in ('convites', 'participando', 'todos') else 'convites'}"
    action = db.get(Action, action_id)
    if action is None or action.type != ActionType.PROMOTION or decisao not in ("aprovar", "descartar"):
        flash(request, "Proposta não encontrada.", "erro")
        return RedirectResponse(back, status_code=303)
    try:
        if decisao == "descartar":
            actions.reject(db, action, actor=f"user:{user.id}", reason="Descartada no painel")
            db.commit()
            flash(request, "Proposta descartada. Nada mudou no Mercado Livre.")
        else:
            actions.approve(db, action, actor=f"user:{user.id}")
            db.commit()
            if action.status == ActionStatus.SIMULATED:
                flash(request, "Aprovado. Modo simulação: nada foi alterado no Mercado Livre.")
            elif action.status == ActionStatus.EXECUTED:
                flash(request, action.result or "Feito no Mercado Livre.")
            else:
                flash(request, f"Não deu certo: {action.result}", "erro")
    except actions.ActionNotAllowed as exc:
        flash(request, str(exc), "erro")
    return RedirectResponse(back, status_code=303)


@router.get("/diferenca")
def price_gap_page(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Mesmo produto com preço muito diferente entre Mercado Livre e Shopee. Só mostra."""
    from app.agents.config import has_real_data
    from app.services.product_compare import PRICE_GAP_PCT, price_gaps

    return render(request, "price_gaps.html", {"rows": price_gaps(db, demo=not has_real_data(db)),
                                               "gap": PRICE_GAP_PCT}, db=db)


# ---------------------------------------------------------------- Planilhas da Shopee
# A pessoa envia a planilha "Informações de vendas" baixada da Shopee; o painel devolve a de preços
# (quem está abaixo da margem sobe o passo desta semana) e a de descontos (quem está acima entra com
# o preço recomendado). Nada é enviado à Shopee: os arquivos ficam por 1 dia numa pasta temporária,
# só para baixar (ver app/services/shopee_sheets.py).

SHEETS_URL = "/precificacao/shopee-planilhas"
SHEETS_MAX_AGE = 24 * 3600
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _sheets_dir():
    import tempfile
    import time
    from pathlib import Path

    folder = Path(tempfile.gettempdir()) / "gerente-planilhas-shopee"
    folder.mkdir(exist_ok=True)
    for old in folder.glob("*.xlsx"):  # limpa os de mais de 1 dia
        try:
            if time.time() - old.stat().st_mtime > SHEETS_MAX_AGE:
                old.unlink()
        except OSError:
            pass
    return folder


@router.get("/shopee-planilhas")
def shopee_sheets_page(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    from app.services import price_fix as pf

    return render(request, "shopee_sheets.html", {"target": pf.get_target(db), "weekly_pct": pf.WEEKLY_PCT,
                                                  "plan": None}, db=db)


@router.post("/shopee-planilhas", dependencies=[Depends(verify_csrf)])
async def shopee_sheets_build(request: Request, arquivo: UploadFile = File(...), desconto_max: str = Form(""),
                              direto: str = Form(""), db: Session = Depends(get_db),
                              user: User = Depends(current_user)):
    import secrets

    from app.agents.config import has_real_data
    from app.services import price_fix as pf
    from app.services import shopee_sheets as ss

    raw = await arquivo.read(ss.MAX_UPLOAD + 1)
    max_pct = parse_percent(desconto_max) if desconto_max.strip() else None
    if desconto_max.strip() and (max_pct is None or not 0 < max_pct < 90):
        flash(request, "Desconto máximo: informe um % entre 1 e 89 (ou deixe em branco).", "erro")
        return RedirectResponse(SHEETS_URL, status_code=303)
    try:
        sheet_rows, _cols = ss.read_sales_sheet(raw)
        target, ending_90 = pf.get_target(db), pf.get_ending_90(db)
        rows = pf.build(db, target_pct=target, ending_90=ending_90, demo=not has_real_data(db))
        plan = ss.decide(sheet_rows, rows, max_discount_pct=max_pct, ending_90=ending_90, direct=direto == "1")
        token = secrets.token_hex(16)
        folder = _sheets_dir()
        if plan.prices:
            (folder / f"{user.id}-{token}-precos.xlsx").write_bytes(ss.build_price_sheet(raw, plan))
        for part in range(1, plan.discount_parts + 1):
            (folder / f"{user.id}-{token}-desconto-{part}.xlsx").write_bytes(ss.build_discount_sheet(plan, part))
    except (ss.SheetError, ValueError) as exc:
        message = str(exc) if isinstance(exc, ss.SheetError) else "Não consegui ler a planilha. Baixe de novo na Shopee."
        flash(request, message, "erro")
        return RedirectResponse(SHEETS_URL, status_code=303)
    audit.record(db, actor=f"user:{user.id}", event="precificacao.planilhas_shopee",
                 details={"linhas": len(sheet_rows), "precos": len(plan.prices), "descontos": len(plan.discounts),
                          "fora": len(plan.skipped), "desconto_max": max_pct, "margem": target,
                          "direto_ao_ideal": direto == "1"})
    db.commit()
    return render(request, "shopee_sheets.html", {"target": target, "weekly_pct": pf.WEEKLY_PCT, "plan": plan,
                                                  "token": token, "max_pct": max_pct, "limit": ss.DISCOUNT_LIMIT,
                                                  "direct": direto == "1",
                                                  "file_name": (arquivo.filename or "")[:80]}, db=db)


@router.post("/shopee-planilhas/conferir", dependencies=[Depends(verify_csrf)])
async def shopee_sheets_check(request: Request, vendas: UploadFile = File(...), desconto: UploadFile | None = File(None),
                              db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Conferir margens: preço normal (planilha de vendas) e com desconto (planilha da promoção)."""
    from app.agents.config import has_real_data
    from app.services import price_fix as pf
    from app.services import shopee_sheets as ss

    try:
        sheet_rows, _cols = ss.read_sales_sheet(await vendas.read(ss.MAX_UPLOAD + 1))
        discount_raw = await desconto.read(ss.MAX_UPLOAD + 1) if desconto is not None and desconto.filename else b""
        discounts = ss.read_discount_sheet(discount_raw) if discount_raw else {}
    except ss.SheetError as exc:
        flash(request, str(exc), "erro")
        return RedirectResponse(SHEETS_URL, status_code=303)
    except ValueError:
        flash(request, "Não consegui ler a planilha. Baixe de novo na Shopee.", "erro")
        return RedirectResponse(SHEETS_URL, status_code=303)
    target, ending_90 = pf.get_target(db), pf.get_ending_90(db)
    rows = pf.build(db, target_pct=target, ending_90=ending_90, demo=not has_real_data(db))
    checks = ss.check_margins(sheet_rows, discounts, rows)
    done = [c for c in checks if c.margin_pct is not None]
    below = [c for c in done if c.margin_pct < target - 0.05]  # 0,05 ponto de folga para arredondamento
    audit.record(db, actor=f"user:{user.id}", event="precificacao.margens_shopee_conferidas",
                 details={"linhas": len(checks), "com_desconto": sum(1 for c in checks if c.discount_cents),
                          "abaixo": len(below), "margem": target})
    db.commit()
    return render(request, "shopee_sheets.html", {
        "target": target, "weekly_pct": pf.WEEKLY_PCT, "plan": None, "checks": checks, "check_below": below,
        "check_done": done, "check_discounts": sum(1 for c in checks if c.discount_cents),
        "check_skipped": [c for c in checks if c.margin_pct is None]}, db=db)


@router.get("/shopee-planilhas/{token}/{kind}")
def shopee_sheets_download(token: str, kind: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Baixa um arquivo gerado (só quem gerou; vale 1 dia)."""
    import re as _re

    from fastapi import HTTPException

    if not _re.fullmatch(r"[0-9a-f]{32}", token) or not _re.fullmatch(r"precos|desconto-\d{1,2}", kind):
        raise HTTPException(status_code=404)
    path = _sheets_dir() / f"{user.id}-{token}-{kind}.xlsx"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Arquivo vencido: envie a planilha de novo.")
    name = "shopee-precos.xlsx" if kind == "precos" else f"shopee-{kind}.xlsx"
    return Response(path.read_bytes(), media_type=XLSX,
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


# ---------------------------------------------------------------- Planilha do Mercado Livre
# A pessoa envia a planilha de anúncios baixada do ML (Alterar pelo Excel); o painel devolve o mesmo
# arquivo só com as linhas cujo preço muda, no preço ideal da Correção de preço. Nada é enviado ao ML
# (ver app/services/ml_sheet.py). Os arquivos ficam 1 dia na mesma pasta temporária da Shopee.

ML_SHEET_URL = "/precificacao/ml-planilha"


@router.get("/ml-planilha")
def ml_sheet_page(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    from app.services import price_fix as pf

    return render(request, "ml_sheet.html", {"target": pf.get_target(db), "ads": pf.get_ads_pct(db),
                                             "plan": None}, db=db)


@router.post("/ml-planilha", dependencies=[Depends(verify_csrf)])
async def ml_sheet_build(request: Request, arquivo: UploadFile = File(...), acima: str = Form("fica"),
                         grandes: str = Form(""), busca: str = Form(""),
                         db: Session = Depends(get_db), user: User = Depends(current_user)):
    import secrets

    from app.agents.config import has_real_data
    from app.services import ml_sheet as ms
    from app.services import price_fix as pf

    raw = await arquivo.read(ms.MAX_UPLOAD + 1)
    try:
        sheet_rows, _cols = ms.read_ml_sheet(raw)
        target = pf.get_target(db)
        rows = pf.build(db, target_pct=target, ending_90=pf.get_ending_90(db), demo=not has_real_data(db))
        acima = acima if acima in ("fica", "desconto", "desce") else "fica"
        plan = ms.decide(sheet_rows, rows, lower=acima == "desce", restore=acima == "desconto", big=grandes == "1",
                         query=busca.strip()[:80])
        token = secrets.token_hex(16)
        if plan.changes:
            import json

            (_sheets_dir() / f"{user.id}-{token}-ml.xlsx").write_bytes(ms.build_ml_sheet(raw, plan))
            (_sheets_dir() / f"{user.id}-{token}-ml.json").write_text(json.dumps(
                {d.row.item_id: d.new_cents for d in plan.changes if d.new_cents}))
    except (ms.SheetError, ValueError) as exc:
        message = str(exc) if isinstance(exc, ms.SheetError) else f"Não consegui ler a planilha. {ms.HELP}"
        flash(request, message, "erro")
        return RedirectResponse(ML_SHEET_URL, status_code=303)
    audit.record(db, actor=f"user:{user.id}", event="precificacao.planilha_ml",
                 details={"linhas": len(sheet_rows), "sobem": len(plan.of("sobe")), "descem": len(plan.of("desce")),
                          "fora": len(plan.of("fora")), "margem": target, "acima_da_margem": acima,
                          "quedas_grandes": grandes == "1", "busca": busca.strip()[:80]})
    db.commit()
    return render(request, "ml_sheet.html", {"target": target, "ads": pf.get_ads_pct(db), "plan": plan,
                                             "token": token, "acima": acima, "big": grandes == "1",
                                             "busca": busca.strip()[:80],
                                             "file_name": (arquivo.filename or "")[:80]}, db=db)


@router.post("/ml-planilha/{token}/propor", dependencies=[Depends(verify_csrf)])
def ml_sheet_propose(request: Request, token: str, db: Session = Depends(get_db),
                     user: User = Depends(current_user)):
    """Cria as mudanças de preço da planilha para aprovação em Preços em massa (sem o Excel do ML)."""
    import json
    import re as _re

    from fastapi import HTTPException

    from app.services import ml_sheet as ms

    if not _re.fullmatch(r"[0-9a-f]{32}", token):
        raise HTTPException(status_code=404)
    path = _sheets_dir() / f"{user.id}-{token}-ml.json"
    if not path.is_file():
        flash(request, "Arquivo vencido: envie a planilha de novo.", "erro")
        return RedirectResponse(ML_SHEET_URL, status_code=303)
    targets = {str(k): int(v) for k, v in json.loads(path.read_text()).items()}
    created, same = ms.propose_prices(db, targets, actor=f"user:{user.id}")
    audit.record(db, actor=f"user:{user.id}", event="precificacao.planilha_ml_propor",
                 details={"criadas": created, "ja_no_preco": same})
    db.commit()
    flash(request, f"{plural(created, 'mudança')} de preço para aprovar logo abaixo"
                   + (f" ({plural(same, 'anúncio')} já no preço da planilha)." if same else "."))
    return RedirectResponse("/precificacao/massa", status_code=303)


@router.get("/ml-planilha/{token}")
def ml_sheet_download(token: str, user: User = Depends(current_user)):
    """Baixa a planilha gerada (só quem gerou; vale 1 dia)."""
    import re as _re

    from fastapi import HTTPException

    if not _re.fullmatch(r"[0-9a-f]{32}", token):
        raise HTTPException(status_code=404)
    path = _sheets_dir() / f"{user.id}-{token}-ml.xlsx"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Arquivo vencido: envie a planilha de novo.")
    return Response(path.read_bytes(), media_type=XLSX,
                    headers={"Content-Disposition": 'attachment; filename="mercadolivre-precos.xlsx"'})
