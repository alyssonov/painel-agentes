"""Seção Anúncios: qualidade dos anúncios (Mercado Livre) e sugestões de texto do agente, com aprovação."""

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import actions
from app.core.db import get_db
from app.models import Action, Listing, ListingQuality
from app.models.enums import ActionStatus, ActionType
from app.models.user import User
from app.services.search import matches, terms
from app.web.auth import current_user, verify_csrf
from app.web.templating import flash, render

router = APIRouter(prefix="/anuncios")

MAX_DESCRIPTION = 5000
MAX_TITLE = 60
LEVELS = {"Profissional": "ok", "Satisfatória": "atencao", "Básica": "erro"}


SEARCH_LIMIT = 200


def search_listings(db: Session, query: str) -> list[dict]:
    """Todos os anúncios (ML e Shopee) que têm as palavras buscadas, em qualquer ordem."""
    wanted = terms(query)
    if not wanted:
        return []
    quality = {q.item_id: q for q in db.scalars(select(ListingQuality))}
    found = []
    for listing in db.scalars(select(Listing).order_by(Listing.title)):
        if matches(wanted, listing.title, listing.variation_label, listing.sku, listing.item_id, listing.external_id):
            found.append({"l": listing, "q": quality.get(listing.item_id)})
            if len(found) >= SEARCH_LIMIT:
                break
    return found


@router.get("")
def listings_page(request: Request, busca: str = "", db: Session = Depends(get_db),
                  user: User = Depends(current_user)):
    busca = busca.strip()[:80]
    queue = []
    for action in db.scalars(select(Action).where(
            Action.type == ActionType.UPDATE_LISTING,
            Action.status.in_([ActionStatus.PENDING, ActionStatus.FAILED])).order_by(Action.created_at)):
        quality = db.get(ListingQuality, int(action.target_id))
        if quality is not None:
            queue.append({"a": action, "q": quality})
    rows = list(db.scalars(select(ListingQuality).where(ListingQuality.score.is_not(None))
                           .order_by(ListingQuality.score).limit(80)))
    counts = {name: 0 for name in LEVELS}
    for row in db.scalars(select(ListingQuality)):
        if row.level_wording in counts:
            counts[row.level_wording] += 1
    return render(request, "listings.html", {"queue": queue, "rows": rows, "counts": counts, "levels": LEVELS,
                                             "max_description": MAX_DESCRIPTION, "max_title": MAX_TITLE,
                                             "busca": busca, "found": search_listings(db, busca) if busca else None,
                                             "search_limit": SEARCH_LIMIT}, db=db)


CONVERSION_TABS = {"pouca_venda": "Muita visita, pouca venda", "todos": "Todos"}


@router.get("/conversao")
def conversion_page(request: Request, canal: str = "", aba: str = "pouca_venda", db: Session = Depends(get_db),
                    user: User = Depends(current_user)):
    """Visitas → vendas de cada anúncio, e quanto das vendas vem da publicidade (só leitura)."""
    from app.agents.config import has_real_data
    from app.services.conversion import conversion_view

    canal = canal if canal in ("", "ml", "shopee") else ""
    view = conversion_view(db, channel=canal, demo=not has_real_data(db))
    low = [i for i in view.items if i.low]
    aba = aba if aba in CONVERSION_TABS else "pouca_venda"
    if aba == "pouca_venda" and not low:
        aba = "todos"
    return render(request, "conversion.html", {
        "v": view, "items": (low if aba == "pouca_venda" else view.items)[:200], "low_count": len(low),
        "canal": canal, "aba": aba, "tabs": CONVERSION_TABS,
    }, db=db)


@router.post("/acao/{action_id}/aprovar", dependencies=[Depends(verify_csrf)])
def approve(request: Request, action_id: int, descricao: str = Form(""), titulo: str = Form(""),
            db: Session = Depends(get_db), user: User = Depends(current_user)):
    action = db.get(Action, action_id)
    description = (descricao or "").replace("\r\n", "\n").strip()
    title = " ".join((titulo or "").split()) or None
    if action is None or action.type != ActionType.UPDATE_LISTING:
        flash(request, "Sugestão não encontrada.", "erro")
    elif not description or len(description) > MAX_DESCRIPTION:
        flash(request, f"A descrição precisa ter de 1 a {MAX_DESCRIPTION} caracteres.", "erro")
    elif title and len(title) > MAX_TITLE:
        flash(request, f"O título pode ter no máximo {MAX_TITLE} caracteres.", "erro")
    else:
        edited = {**action.payload, "description": description, "title": title if action.payload.get("title") else None}
        try:
            actions.approve(db, action, actor=f"user:{user.id}", edited_payload=edited)
            db.commit()
            if action.status == ActionStatus.SIMULATED:
                flash(request, "Aprovado. Modo simulação: nada foi alterado no Mercado Livre.")
            elif action.status == ActionStatus.EXECUTED:
                flash(request, action.result or "Anúncio atualizado.")
            else:
                flash(request, f"O anúncio não foi alterado: {action.result}", "erro")
        except actions.ActionNotAllowed as exc:
            flash(request, str(exc), "erro")
    return RedirectResponse("/anuncios", status_code=303)


@router.post("/acao/{action_id}/descartar", dependencies=[Depends(verify_csrf)])
def reject(request: Request, action_id: int, db: Session = Depends(get_db), user: User = Depends(current_user)):
    action = db.get(Action, action_id)
    if action is not None and action.type == ActionType.UPDATE_LISTING:
        try:
            actions.reject(db, action, actor=f"user:{user.id}", reason="Descartada no painel")
            db.commit()
            flash(request, "Sugestão descartada. O anúncio não mudou.")
        except actions.ActionNotAllowed as exc:
            flash(request, str(exc), "erro")
    return RedirectResponse("/anuncios", status_code=303)


# --- Impulsionar na Shopee (agente "impulsionar") -------------------------------------

BOOST_URL = "/anuncios/impulsionar"


@router.get("/impulsionar")
def boost_page(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Anúncios impulsionados agora, a proposta do agente (aprovar/descartar) e o histórico."""
    from datetime import datetime

    from app.agents.boost import BOOST_HOURS, SLOTS, SLUG, boosted_snapshot, candidates, pending_boost
    from app.agents.config import agent_rules, has_real_data
    from app.models import Agent

    real = has_real_data(db)
    agent = db.scalar(select(Agent).where(Agent.slug == SLUG))
    rules = agent_rules(agent) if agent else {"dias_vendas": 30, "estoque_minimo": 1, "produtos_por_vez": 5}
    snap = boosted_snapshot(db) if real else {}
    titles = {li.item_id: li.title for li in db.scalars(select(Listing).where(Listing.channel == "shopee"))}
    boosted = [{"item_id": str(i.get("item_id")), "title": titles.get(str(i.get("item_id")), str(i.get("item_id"))),
                "minutes": round(int(i.get("cool_down_second") or 0) / 60)} for i in snap.get("items") or []]
    read_at = datetime.fromisoformat(snap["read_at"]) if snap.get("read_at") else None
    preview = candidates(db, days=int(rules["dias_vendas"]), min_stock=int(rules["estoque_minimo"]),
                         exclude={b["item_id"] for b in boosted}, demo=not real)[:int(rules["produtos_por_vez"])]
    history = list(db.scalars(select(Action).where(Action.type == ActionType.BOOST_ITEMS,
                                                   Action.status != ActionStatus.PENDING)
                              .order_by(Action.id.desc()).limit(10)))
    return render(request, "boost.html", {
        "agent": agent, "rules": rules, "pending": pending_boost(db), "boosted": boosted, "read_at": read_at,
        "preview": preview, "history": history, "real": real, "slots": SLOTS, "hours": BOOST_HOURS,
    }, db=db)


@router.post("/impulsionar/{action_id}/aprovar", dependencies=[Depends(verify_csrf)])
def boost_approve(request: Request, action_id: int, db: Session = Depends(get_db),
                  user: User = Depends(current_user)):
    action = db.get(Action, action_id)
    if action is None or action.type != ActionType.BOOST_ITEMS:
        flash(request, "Proposta não encontrada.", "erro")
        return RedirectResponse(BOOST_URL, status_code=303)
    try:
        actions.approve(db, action, actor=f"user:{user.id}")
        db.commit()
        if action.status == ActionStatus.SIMULATED:
            flash(request, "Aprovado. Modo simulação: nada foi enviado à Shopee.")
        elif action.status == ActionStatus.EXECUTED:
            flash(request, action.result or "Anúncios impulsionados.")
        else:
            flash(request, f"A Shopee não impulsionou: {action.result}", "erro")
    except actions.ActionNotAllowed as exc:
        flash(request, str(exc), "erro")
    return RedirectResponse(BOOST_URL, status_code=303)


@router.post("/impulsionar/{action_id}/descartar", dependencies=[Depends(verify_csrf)])
def boost_reject(request: Request, action_id: int, db: Session = Depends(get_db),
                 user: User = Depends(current_user)):
    action = db.get(Action, action_id)
    if action is not None and action.type == ActionType.BOOST_ITEMS:
        try:
            actions.reject(db, action, actor=f"user:{user.id}", reason="Descartada no painel")
            db.commit()
            flash(request, "Proposta descartada. Nada foi impulsionado.")
        except actions.ActionNotAllowed as exc:
            flash(request, str(exc), "erro")
    return RedirectResponse(BOOST_URL, status_code=303)


@router.get("/tendencias")
def trends_page(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Buscas em alta no Mercado Livre e se a loja tem anúncio para cada uma (só leitura)."""
    from app.agents.config import has_real_data
    from app.services.trends import trends_view

    return render(request, "trends.html", {"v": trends_view(db, demo=not has_real_data(db))}, db=db)


@router.get("/disputa")
def rivals_page(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Anúncios do Mercado Livre do mesmo produto que disputam as visitas entre si. Só leitura."""
    from app.agents.config import has_real_data
    from app.services.conversion import DAYS
    from app.services.rivals import rival_groups

    return render(request, "rivals.html", {"groups": rival_groups(db, demo=not has_real_data(db)),
                                           "days": DAYS}, db=db)


@router.get("/sem-ligacao")
def unlinked_page(request: Request, aba: str = "anuncio", db: Session = Depends(get_db),
                  user: User = Depends(current_user)):
    """Anúncios sem produto do Olist ligado (pelo SKU) e produtos do Olist sem anúncio. Só leitura."""
    from app.agents.config import has_real_data
    from app.services.unlinked import unlinked_view

    aba = aba if aba in ("anuncio", "produto") else "anuncio"
    return render(request, "unlinked.html", {"v": unlinked_view(db, demo=not has_real_data(db)), "aba": aba}, db=db)
