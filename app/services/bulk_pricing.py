"""Precificação em massa (Mercado Livre): prévia e propostas — nada muda sem aprovação.

Mesma conta de lucro do agente de Preços (app/agents/prices.py):
    lucro(p) = p − taxa(p) − frete − custo do produto (Onix; sem ele, Olist) − imposto(p)
A taxa vem da referência oficial de preço do ML de cada anúncio. As mudanças
viram Ações "mudar_preco" no ActionGateway: aprovar (uma a uma ou em lote) é que
envia ao Mercado Livre — e no modo simulação nada é enviado.

Ficam de fora (como no agente): automatização de preços do ML ligada, anúncio
com variações, anúncio em promoção e produto sem custo. Nas regras da Correção de
preço entram todos os anúncios ativos (não só os com referência do ML), e a
promoção vira aviso (o preço novo substitui).
"""

import math
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.config import agent_rules
from app.core import actions
from app.models import Action, Agent, Listing, PriceReference, Product
from app.models.enums import ActionStatus, ActionType, Channel
from app.services.marketplace_fees import load_fees
from app.services.pricing_calc import round_up_price
from app.services.search import matches, terms
from app.services.store_settings import get_setting
from app.services.costs import unit_cost

RULES = {"ideal": "Preço ideal da Correção de preço", "ideal_exato": "Preço ideal exato (sobe ou desce)",
         "desconto": "Desconto até o preço ideal (acima da margem)",
         "margem": "Preço para uma margem", "reajuste": "Reajuste em %", "referencia": "Ir para a referência do ML"}
MAX_ROWS = 300
MAX_DECIDE = 100  # aprovações por vez (cada uma é uma chamada ao Mercado Livre)
BIG_CHANGE_PCT = 30.0
DISCOUNT_DAYS = 14  # prazo máximo do desconto individual do ML (doc. "Desconto individual", 08/12/2026)


@dataclass
class Rule:
    kind: str = "ideal"
    value: float = 20.0  # margem desejada (%) ou reajuste (%)
    ending_90: bool = True
    q: str = ""


@dataclass
class PreviewRow:
    ref: PriceReference
    sku: str | None
    cost_cents: int | None
    new_cents: int | None
    profit_now: int | None
    profit_new: int | None
    blocked: str | None  # motivo de não poder mudar
    warnings: list[str]
    pending: bool

    @property
    def margin_now(self) -> float | None:
        return self.profit_now / self.ref.current_cents * 100 if self.profit_now is not None and self.ref.current_cents else None

    @property
    def margin_new(self) -> float | None:
        return self.profit_new / self.new_cents * 100 if self.profit_new is not None and self.new_cents else None

    @property
    def change_pct(self) -> float | None:
        if not self.new_cents or not self.ref.current_cents:
            return None
        return (self.new_cents - self.ref.current_cents) / self.ref.current_cents * 100

    @property
    def selectable(self) -> bool:
        return not self.blocked and self.new_cents is not None and self.new_cents != self.ref.current_cents

    @property
    def preselected(self) -> bool:
        return self.selectable and not self.warnings


def _fee_rate(ref: PriceReference, fallback_pct: float) -> float:
    if ref.suggested_cents and ref.selling_fee_cents:
        return ref.selling_fee_cents / ref.suggested_cents
    return fallback_pct / 100


def _profit(ref: PriceReference, price: int, cost: int, tax_pct: float, rate: float) -> int:
    return round(price - price * rate - ref.shipping_fee_cents - cost - price * tax_pct / 100)


def min_margin(db: Session) -> float:
    agent = db.scalar(select(Agent).where(Agent.slug == "precos"))
    return float(agent_rules(agent)["margem_minima_pct"]) if agent else 15.0


def _target_price(rule: Rule, ref: PriceReference, cost: int, tax_pct: float, rate: float) -> int | None:
    if rule.kind == "margem":
        room = 1 - rate - tax_pct / 100 - rule.value / 100
        if room <= 0:
            return None
        price = math.ceil((ref.shipping_fee_cents + cost) / room)
    elif rule.kind == "reajuste":
        price = round(ref.listed_cents * (1 + rule.value / 100))
    else:
        price = ref.suggested_cents or None
    if price is None or price <= 0:
        return None
    return round_up_price(price, True) if rule.ending_90 else price


def preview(db: Session, rule: Rule) -> tuple[list[PreviewRow], float]:
    tax_pct = float(get_setting(db, "tax_rate_pct") or 0)
    fallback = float(load_fees(db)["ml_classico"]["fallback_pct"])
    floor_margin = min_margin(db)
    stmt = select(PriceReference).where(PriceReference.channel == Channel.ML).order_by(PriceReference.title)
    products = {p.id: p for p in db.scalars(select(Product))}
    pending = {a.target_id for a in db.scalars(select(Action).where(
        Action.type == (ActionType.PROMOTION if rule.kind == "desconto" else ActionType.UPDATE_PRICE),
        Action.target_type == "anuncio", Action.status.in_([ActionStatus.PENDING, ActionStatus.FAILED])))}
    ideal = _ideal_by_item(db) if rule.kind in ("ideal", "ideal_exato", "desconto") else {}
    if ideal:
        _ensure_refs(db, ideal)
    wanted = terms(rule.q)
    # Só anúncios ativos: referência de anúncio encerrado ou pausado (ex.: sem título, "sem custo") não entra
    # na prévia (pedido do dono em 09/12/2026).
    status = {}
    for item_id, st in db.execute(select(Listing.item_id, Listing.status).where(Listing.channel == Channel.ML)):
        status[item_id] = status.get(item_id, False) or st == "active"
    refs = [ref for ref in db.scalars(stmt) if status.get(ref.item_id, bool(ref.title)) and matches(
        wanted, ref.title, ref.item_id, products[ref.product_id].sku if ref.product_id in products else None)]
    rows = []
    for ref in refs[:MAX_ROWS]:
        product = products.get(ref.product_id) if ref.product_id else None
        cost = (unit_cost(product, db) or None) if product else None
        blocked = None
        if ref.automated:
            blocked = "Automatização de preços do ML ligada"
        elif ref.has_variations:
            blocked = "Anúncio com variações"
        elif ref.promoted and not ideal:
            blocked = "Em promoção (ajuste no ML)"
        elif not cost:
            blocked = "Sem custo (nem no Onix nem no Olist)"
        rate = _fee_rate(ref, fallback)
        new = profit_new = None
        warnings: list[str] = []
        profit_now = _profit(ref, ref.current_cents, cost, tax_pct, rate) if cost else None
        if not blocked and rule.kind in ("ideal", "ideal_exato"):
            # Mesma conta da Correção de preço (margem desejada + publicidade + taxa real). "ideal" só sobe
            # quem está abaixo da margem; "ideal_exato" também desce quem está acima (ex.: preço que outra
            # regra mexeu hoje — sem desconto em cima de aumento do mesmo dia, 08/12/2026).
            fix = ideal.get(ref.item_id)
            now_margin = fix.margin_at(ref.current_cents) if fix else None
            if now_margin is not None:  # lucro atual pela mesma conta da Correção de preço
                profit_now = round(ref.current_cents * now_margin / 100)
            if fix is None or not fix.ideal_cents:
                blocked = "Sem preço ideal na Correção de preço"
            elif rule.kind == "ideal" and not fix.below:
                blocked = "Já está na margem (acima dela: dê desconto)"
            elif fix.ideal_cents == ref.current_cents:
                blocked = "Já está no preço ideal"
            else:
                new = fix.ideal_cents
                margin = fix.margin_at(new)
                profit_new = round(new * margin / 100) if margin is not None else None
                if ref.promoted:
                    # A leitura do ML ainda mostra promoção (pode ser antiga: o dono tirou as promoções à mão
                    # em 08/12/2026). O preço novo vale para o anúncio; subir o preço tira o desconto.
                    warnings.append("estava em promoção no ML: confira")
                change = (new - ref.current_cents) / ref.current_cents * 100 if ref.current_cents else 0
                if abs(change) > BIG_CHANGE_PCT:
                    warnings.append(f"muda mais de {BIG_CHANGE_PCT:.0f}%")
        elif not blocked and rule.kind == "desconto":
            # Acima da margem: o preço do anúncio fica (é real) e o desconto leva ao ideal. Nunca sobe o
            # preço para dar desconto (CDC art. 37). O ML aceita de 5% a 80% de desconto.
            fix = ideal.get(ref.item_id)
            off = ((ref.current_cents - fix.ideal_cents) / ref.current_cents * 100
                   if fix and fix.ideal_cents and ref.current_cents else 0)
            if fix is None or not fix.ideal_cents:
                blocked = "Sem preço ideal na Correção de preço"
            elif fix.below:
                blocked = "Abaixo da margem: suba o preço (sem desconto)"
            elif fix.estimated_fee:
                # Sem venda em 30 dias nem referência do ML, o frete fica fora da conta (desde 03/2026 o ML
                # cobra frete também abaixo de R$ 79) e o ideal sai baixo demais (08/12/2026).
                blocked = "Sem venda em 30 dias: taxa e frete estimados (confira na Calculadora)"
            elif ref.promoted:
                blocked = "Em promoção (ajuste no ML)"
            elif off < 5:
                blocked = "Desconto menor que 5% (o Mercado Livre não aceita)"
            elif off >= 80:
                blocked = "Desconto de 80% ou mais (o Mercado Livre não aceita)"
            else:
                new = fix.ideal_cents
                margin = fix.margin_at(new)
                profit_new = round(new * margin / 100) if margin is not None else None
                if off > 50:
                    warnings.append("desconto acima de 50%")
                if ref.costs_price_cents and ref.costs_price_cents >= 7900 > new:
                    # Taxa e frete foram lidos no preço de hoje (R$ 79 ou mais); abaixo disso o ML cobra
                    # diferente. Vem desmarcado para conferir na Calculadora (09/12/2026).
                    warnings.append("fica abaixo de R$ 79: confira a taxa na Calculadora")
        elif not blocked:
            new = _target_price(rule, ref, cost, tax_pct, rate)
            if new is None:
                blocked = "Margem impossível com as taxas deste anúncio" if rule.kind == "margem" else \
                    "Sem referência de preço do ML"
            else:
                profit_new = _profit(ref, new, cost, tax_pct, rate)
                if profit_new < 0:
                    warnings.append("dá prejuízo")
                elif profit_new / new * 100 < floor_margin:
                    warnings.append(f"abaixo da margem mínima ({floor_margin:.0f}%)")
                change = abs(new - ref.current_cents) / ref.current_cents * 100 if ref.current_cents else 0
                if change > BIG_CHANGE_PCT:
                    warnings.append(f"muda mais de {BIG_CHANGE_PCT:.0f}%")
        rows.append(PreviewRow(ref, product.sku if product else None, cost, new, profit_now, profit_new, blocked,
                               warnings, str(ref.id) in pending))
    return rows, floor_margin


def _ensure_refs(db: Session, ideal: dict) -> None:
    """Garante uma linha para cada anúncio ativo do ML da Correção de preço (08/12/2026).

    A referência oficial de preço do ML só existe para parte dos anúncios (73 de ~240 na loja); sem ela
    o anúncio não aparecia aqui. A linha criada fica sem ``status`` (o agente de Preços a ignora) e
    guarda o preço do anúncio; a leitura do ML preenche o resto se o anúncio ganhar referência.
    """
    from app.agents.config import has_real_data
    from app.core.db import utcnow
    from app.models import Listing

    demo = not has_real_data(db)
    have = {r.item_id: r for r in db.scalars(select(PriceReference).where(PriceReference.channel == Channel.ML))}
    for item_id, fix in ideal.items():
        listings = list(db.scalars(select(Listing).where(Listing.channel == Channel.ML,
                                                         Listing.item_id == item_id)))
        variations = len(listings) > 1 or any(li.variation_label for li in listings)
        row = have.get(item_id)
        if row is None:
            row = PriceReference(channel=Channel.ML, item_id=item_id, checked_at=utcnow(),
                                 is_demo=demo)
            db.add(row)
        # Preço do anúncio (lido de hora em hora) é o mais atual: a referência do ML só é lida a cada 12 h e
        # em 08/12/2026 mostrava preços que o ML nunca aplicou (conferido com a planilha do ML do dono).
        row.current_cents = row.listed_cents = fix.listing.price_cents
        if row.status is not None:
            continue  # o resto vem da referência do ML
        row.title = fix.listing.title
        row.has_variations = variations
        row.product_id = fix.listing.product_id if not variations else None
    db.flush()


def _ideal_by_item(db: Session) -> dict:
    """Linhas da Correção de preço do Mercado Livre, por código do anúncio."""
    from app.agents.config import has_real_data
    from app.services import price_fix as pf

    rows = pf.build(db, target_pct=pf.get_target(db), ending_90=pf.get_ending_90(db), demo=not has_real_data(db))
    return {r.listing.item_id: r for r in rows if r.listing.channel == Channel.ML}


def describe(rule: Rule) -> str:
    if rule.kind == "desconto":
        return f"desconto até o preço ideal, por {DISCOUNT_DAYS} dias"
    if rule.kind == "ideal":
        return "preço ideal da Correção de preço"
    if rule.kind == "ideal_exato":
        return "preço ideal exato da Correção de preço"
    if rule.kind == "margem":
        text = f"preço para {rule.value:g}% de margem"
    elif rule.kind == "reajuste":
        text = f"reajuste de {rule.value:+g}%"
    else:
        text = "preço de referência do Mercado Livre"
    return text + (" (final ,90)" if rule.ending_90 else "")


def propose_selected(db: Session, rule: Rule, ref_ids: set[int], *, actor: str) -> int:
    """Cria as propostas para os anúncios marcados (refazendo a conta no servidor)."""
    rows, _floor = preview(db, rule)
    created = 0
    for row in rows:
        if row.ref.id not in ref_ids or not row.selectable:
            continue
        if rule.kind == "desconto":
            _propose_discount(db, row, actor=actor)
            created += 1
            continue
        for old in db.scalars(select(Action).where(
                Action.type == ActionType.UPDATE_PRICE, Action.target_id == str(row.ref.id),
                Action.status.in_([ActionStatus.PENDING, ActionStatus.FAILED]))):
            actions.reject(db, old, actor=actor, reason="Substituída pela precificação em massa")
        actions.propose(db, agent_slug=None, type=ActionType.UPDATE_PRICE, channel=row.ref.channel,
                        target_type="anuncio", target_id=row.ref.id,
                        payload={"price_cents": row.new_cents, "old_cents": row.ref.current_cents,
                                 "item_id": row.ref.item_id},
                        topic="massa", reason=f"Precificação em massa: {describe(rule)}.")
        created += 1
    return created


def _propose_discount(db: Session, row: PreviewRow, *, actor: str) -> None:
    """Desconto individual (PRICE_DISCOUNT) de hoje até 13 dias depois (14 dias, o máximo do ML)."""
    from datetime import timedelta

    from app.core.timeutil import local_today

    for old in db.scalars(select(Action).where(
            Action.type == ActionType.PROMOTION, Action.target_type == "anuncio",
            Action.target_id == str(row.ref.id), Action.status.in_([ActionStatus.PENDING, ActionStatus.FAILED]))):
        actions.reject(db, old, actor=actor, reason="Substituída pela precificação em massa")
    start = local_today()
    finish = start + timedelta(days=DISCOUNT_DAYS - 1)
    actions.propose(db, agent_slug=None, type=ActionType.PROMOTION, channel=Channel.ML, target_type="anuncio",
                    target_id=row.ref.id,
                    payload={"op": "entrar", "promotion_type": "PRICE_DISCOUNT", "promotion_id": None,
                             "item_id": row.ref.item_id, "price_cents": row.new_cents,
                             "old_cents": row.ref.current_cents, "start": start.isoformat(),
                             "finish": finish.isoformat()},
                    topic="massa", reason=f"Desconto individual até {finish.strftime('%d/%m')} (preço ideal).")


def pending_prices(db: Session) -> list[tuple[Action, PriceReference | None]]:
    """Mudanças de preço e descontos da precificação em massa aguardando aprovação (ou que falharam)."""
    # Só as da precificação em massa: as do Agente de Preços (outra conta, segue a concorrência) ficam na
    # tela dele — aprovadas aqui em lote junto com as outras, baixaram preços por engano em 08/12/2026.
    rows = list(db.scalars(select(Action).where(
        Action.topic == "massa",
        (Action.type == ActionType.UPDATE_PRICE)
        | ((Action.type == ActionType.PROMOTION) & (Action.target_type == "anuncio")),
        Action.status.in_([ActionStatus.PENDING, ActionStatus.FAILED])).order_by(Action.created_at.desc())))
    refs = {r.id: r for r in db.scalars(select(PriceReference).where(
        PriceReference.id.in_([int(a.target_id) for a in rows if a.target_id.isdigit()])))}
    return [(a, refs.get(int(a.target_id)) if a.target_id.isdigit() else None) for a in rows]
