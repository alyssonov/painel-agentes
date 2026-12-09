"""Planilha do Mercado Livre preenchida com o preço ideal da Correção de preço (08/12/2026).

A pessoa baixa no Mercado Livre a planilha de anúncios (Anúncios → Alterar pelo Excel → baixar) e
envia aqui. O painel devolve O MESMO arquivo só com as linhas que mudam e, nelas, só a coluna
"Preço" trocada:

- **Abaixo da margem** (margem desejada + publicidade, a conta da Correção de preço): o preço sobe
  para o ideal.
- **Acima da margem:** fica como está — a não ser que a pessoa marque "Baixar ao preço ideal".
- **Ficam de fora** (com o motivo na tela): anúncio com variações, sem custo/sem preço ideal, queda
  de quem não tem venda em 30 dias nem referência do ML (taxa e frete estimados),
  ideal mais que o dobro do preço de hoje ou queda de mais de 50% (quase sempre custo errado, ex.:
  custo de 1 unidade num kit de 10 — conferir antes).

O preço de hoje é o da própria planilha (o real do ML na hora do download), não o guardado no painel.
Nada é enviado ao Mercado Livre: a pessoa sobe o arquivo lá. A coluna de estoque é obrigatória no
modelo e vai como veio — por isso só as linhas que mudam ficam no arquivo e ele deve ser enviado
logo depois de baixado (o Olist volta a sincronizar o estoque de qualquer jeito).

Formato conferido no arquivo baixado pelo dono em 08/12/2026: aba "Anúncios" (sheet4), linha 1 com
os nomes internos (ITEM_ID, SKU, TITLE, PRICE…), linhas 2–6 de títulos/instruções e os anúncios a
partir da 7; preço numérico (300.0); variações repetem o ITEM_ID em várias linhas.
"""

import io
import re
import zipfile
from dataclasses import dataclass, field

from defusedxml import ElementTree

from app.models.enums import Channel
from app.services.search import matches, terms
from app.services.shopee_sheets import (
    MAX_UPLOAD, NS, ROW_RE, SheetError, _cell_value, _col, _read_part, _rezip, _shared_strings,
)

HELP = "Baixe de novo no Mercado Livre: Anúncios → Alterar pelo Excel → Preço → Baixar."
SHEET_NAME = "Anúncios"
MAX_DROP_PCT = 50.0
REL_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
PKG_NS = "{http://schemas.openxmlformats.org/package/2006/relationships}"


@dataclass
class MlRow:
    row_number: int
    item_id: str
    sku: str
    title: str
    price_cents: int | None


@dataclass
class MlDecision:
    row: MlRow
    kind: str                     # "sobe", "desce", "mantem" (vai no arquivo com o preço de hoje) ou "fora"
    new_cents: int | None = None
    reason: str = ""
    margin_now: float | None = None
    cost_cents: int | None = None
    margin_new: float | None = None

    @property
    def change_pct(self) -> float | None:
        if not self.new_cents or not self.row.price_cents:
            return None
        return (self.new_cents - self.row.price_cents) / self.row.price_cents * 100


@dataclass
class MlPlan:
    decisions: list[MlDecision] = field(default_factory=list)

    def of(self, kind: str) -> list[MlDecision]:
        return [d for d in self.decisions if d.kind == kind]

    @property
    def changes(self) -> list[MlDecision]:
        return [d for d in self.decisions if d.kind in ("sobe", "desce", "mantem")]

    def skipped_by_reason(self) -> list[tuple[str, int]]:
        counts: dict[str, int] = {}
        for d in self.of("fora"):
            counts[d.reason] = counts.get(d.reason, 0) + 1
        return sorted(counts.items(), key=lambda kv: -kv[1])


def _sheet_path(z: zipfile.ZipFile) -> str:
    """Caminho do XML da aba "Anúncios" (pelo nome, não pela posição)."""
    try:
        book = ElementTree.fromstring(_read_part(z, "xl/workbook.xml"))
        rels = ElementTree.fromstring(_read_part(z, "xl/_rels/workbook.xml.rels"))
    except KeyError:
        raise SheetError(f"Não parece a planilha do Mercado Livre. {HELP}") from None
    targets = {r.get("Id"): r.get("Target", "") for r in rels.findall(f"{PKG_NS}Relationship")}
    for sheet in book.iter(f"{NS}sheet"):
        if (sheet.get("name") or "").strip() == SHEET_NAME:
            target = targets.get(sheet.get(f"{REL_NS}id"), "").lstrip("/")
            return target if target.startswith("xl/") else "xl/" + target
    raise SheetError(f"Não achei a aba \"Anúncios\". {HELP}")


def _open(raw: bytes) -> tuple[zipfile.ZipFile, str]:
    if len(raw) > MAX_UPLOAD:
        raise SheetError("Arquivo grande demais.")
    try:
        z = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile:
        raise SheetError(f"Não parece a planilha .xlsx do Mercado Livre. {HELP}") from None
    path = _sheet_path(z)
    try:
        z.getinfo(path)
    except KeyError:
        raise SheetError(f"Não achei a aba \"Anúncios\". {HELP}") from None
    return z, path


def _price(text: str) -> int | None:
    try:
        value = float((text or "").strip().replace(",", "."))
    except ValueError:
        return None  # fórmula/traço (linhas de variação) ou vazio
    return round(value * 100) if value > 0 else None


def read_ml_sheet(raw: bytes) -> tuple[list[MlRow], dict[str, str]]:
    """Lê os anúncios da aba "Anúncios". Devolve as linhas e as colunas (ITEM_ID, PRICE…)."""
    z, path = _open(raw)
    strings = _shared_strings(z)
    root = ElementTree.fromstring(_read_part(z, path))
    data = root.find(f"{NS}sheetData")
    columns: dict[str, str] = {}
    rows: list[MlRow] = []
    for row in data.findall(f"{NS}row") if data is not None else []:
        values = {_col(c.get("r", "A")): _cell_value(c, strings).strip() for c in row.findall(f"{NS}c")}
        if not columns:
            found = {v: col for col, v in values.items() if v in ("ITEM_ID", "PRICE", "SKU", "TITLE")}
            if {"ITEM_ID", "PRICE"} <= set(found):
                columns = found
            continue
        item = values.get(columns["ITEM_ID"], "")
        if not re.fullmatch(r"MLB\d+", item):
            continue  # títulos e instruções
        title = values.get(columns.get("TITLE", ""), "")
        if _price(title) is not None or title == "0.0":
            title = ""  # linhas de variação: o título é uma fórmula do ML (valor guardado "0.0")
        rows.append(MlRow(int(row.get("r")), item, values.get(columns.get("SKU", ""), ""), title,
                          _price(values.get(columns["PRICE"], ""))))
    if not columns:
        raise SheetError(f"Não achei as colunas ITEM_ID e PRICE na aba \"Anúncios\". {HELP}")
    return rows, columns


def decide(sheet_rows: list[MlRow], fix_rows: list, *, lower: bool = False, big: bool = False,
           query: str = "", restore: bool = False) -> MlPlan:
    """Uma decisão por linha da planilha (fix_rows = linhas da Correção de preço).

    ``big``: libera as quedas de mais de 50% (a pessoa conferiu o custo — ex.: protetores de escapamento
    que vendem bem, 08/12/2026). ``query``: só os anúncios com estas palavras (título, MLB ou SKU).
    ``restore``: quem está acima da margem vai no arquivo com o preço da própria planilha — o preço que
    já era praticado — para depois receber o desconto individual até o ideal (Preços em massa, regra
    "Desconto até o preço ideal"). Pedido do dono em 08/12/2026: a margem de 10% vale NA PROMOÇÃO.
    O "de" é o preço real de antes, não um preço inventado (CDC art. 37).
    """
    wanted = terms(query)
    by_item = {r.listing.item_id: r for r in fix_rows if r.listing.channel == Channel.ML}
    count: dict[str, int] = {}
    for s in sheet_rows:
        count[s.item_id] = count.get(s.item_id, 0) + 1
    plan = MlPlan()
    for s in sheet_rows:
        d = MlDecision(s, "fora")
        plan.decisions.append(d)
        fix = by_item.get(s.item_id)
        if wanted and not matches(wanted, s.title, s.item_id, s.sku):
            d.reason = "Fora da busca"
            continue
        if count[s.item_id] > 1:
            d.reason = "Anúncio com variações (ajuste no ML)"
            continue
        if not s.price_cents:
            d.reason = "Sem preço na planilha"
            continue
        if fix is None:
            d.reason = "Anúncio fora da Correção de preço (pausado ou sem estoque)"
            continue
        if not fix.ideal_cents:
            d.reason = "Sem custo (nem no Onix nem no Olist)"
            continue
        d.cost_cents = getattr(fix, "cost_cents", None)
        d.margin_now = fix.margin_at(s.price_cents)
        d.margin_new = fix.margin_at(fix.ideal_cents)
        # Sem venda conferida em 30 dias e sem a referência do ML, a taxa é a % da Tabela de taxas e o frete
        # fica de fora — desde 02/03/2026 o ML cobra frete do vendedor também abaixo de R$ 79 (Coleta,
        # Agência, Full). O ideal sai baixo demais: não baixar o preço desses sem conferir (08/12/2026).
        estimated = bool(getattr(fix, "estimated_fee", False))
        if fix.ideal_cents == s.price_cents:
            d.reason = "Já está no preço ideal" + (" (taxa estimada: confira na Calculadora)" if estimated else "")
        elif fix.ideal_cents > 2 * s.price_cents:
            d.reason = "Preço ideal mais que o dobro do de hoje: confira o custo"
            d.new_cents = fix.ideal_cents
        elif fix.ideal_cents > s.price_cents:
            d.kind, d.new_cents = "sobe", fix.ideal_cents
        elif restore:
            d.kind, d.new_cents, d.margin_new = "mantem", s.price_cents, d.margin_now
            d.reason = "Preço de antes (o desconto até o ideal vem depois)"
        elif not lower:
            d.reason = "Acima da margem (fica como está)"
            d.new_cents = fix.ideal_cents
        elif estimated:
            # Vai no arquivo com o preço da própria planilha: se um arquivo anterior já baixou o preço
            # (08/12/2026, antes desta conferência), subir este o devolve ao de antes.
            d.kind, d.new_cents, d.margin_new = "mantem", s.price_cents, d.margin_now
            d.reason = "Sem venda em 30 dias: taxa e frete estimados, confira na Calculadora"
        elif not big and (s.price_cents - fix.ideal_cents) / s.price_cents * 100 > MAX_DROP_PCT:
            d.reason = f"Cairia mais de {MAX_DROP_PCT:.0f}%: confira o custo"
            d.new_cents = fix.ideal_cents
        else:
            d.kind, d.new_cents = "desce", fix.ideal_cents
    return plan


def build_ml_sheet(raw: bytes, plan: MlPlan) -> bytes:
    """O mesmo arquivo do ML, só com as linhas que mudam (renumeradas) e o preço novo nelas."""
    z, path = _open(raw)
    _rows, columns = read_ml_sheet(raw)
    price_col = columns["PRICE"]
    xml = _read_part(z, path).decode("utf-8")
    changes = {d.row.row_number: d.new_cents for d in plan.changes}
    first_data = min((d.row.row_number for d in plan.decisions), default=10**9)
    kept: list[str] = []
    number = 0
    for match in ROW_RE.finditer(xml):
        block = match.group(0)
        old = int(re.search(r'\br="(\d+)"', block).group(1))
        if old < first_data:  # nomes, títulos e instruções: ficam como vieram
            kept.append(block)
            number = old
        elif old in changes:
            number += 1
            kept.append(_price_row(block, old, number, price_col, changes[old]))
    start = xml.index(">", xml.index("<sheetData")) + 1
    end = xml.index("</sheetData>")
    xml = xml[:start] + "".join(kept) + xml[end:]
    xml = re.sub(r'<dimension ref="[^"]*"/>', "", xml, count=1)  # o Excel recalcula
    return _rezip(z, {path: xml.encode("utf-8")})


def _price_row(block: str, old: int, new: int, price_col: str, cents: int) -> str:
    """Renumera a linha e troca a célula do preço por um número, mantendo o estilo do ML."""
    block = re.sub(r'(<row\b[^>]*?\br=")\d+(")', rf"\g<1>{new}\2", block, count=1)
    block = re.sub(rf'(<c\b[^>]*?\br="[A-Z]+){old}(")', rf"\g<1>{new}\2", block)
    ref = f"{price_col}{new}"
    found = re.search(rf'<c\b(?P<attrs>[^>]*?\br="{ref}"[^>]*?)(?:/>|>.*?</c>)', block, re.S)
    style = re.search(r'\bs="(\d+)"', found.group("attrs")) if found else None
    style_attr = f' s="{style.group(1)}"' if style else ""
    cell = f'<c r="{ref}"{style_attr} t="n"><v>{cents / 100:.2f}</v></c>'
    if found:
        return block[:found.start()] + cell + block[found.end():]
    return block.replace("</row>", cell + "</row>")



def propose_prices(db, targets: dict[str, int], *, actor: str) -> tuple[int, int]:
    """Cria mudanças de preço para aprovação (Preços em massa) a partir da planilha (09/12/2026).

    Para quando o "Alterar pelo Excel" do ML não aplica os preços: cada anúncio vira uma proposta
    UPDATE_PRICE que passa pelo ActionGateway (aprovação + conferência no ML). Só entra quem tem preço
    diferente do de hoje (lido de hora em hora). Devolve (criadas, já no preço).
    """
    from sqlalchemy import select

    from app.core import actions
    from app.core.db import utcnow
    from app.models import Action, Listing, PriceReference
    from app.models.enums import ActionStatus, ActionType, Channel

    listings: dict[str, list] = {}
    for listing in db.scalars(select(Listing).where(Listing.channel == Channel.ML, Listing.status == "active")):
        listings.setdefault(listing.item_id, []).append(listing)
    refs = {r.item_id: r for r in db.scalars(select(PriceReference).where(PriceReference.channel == Channel.ML))}
    created = same = 0
    for item_id, price in targets.items():
        group = listings.get(item_id)
        if not group or len(group) > 1 or group[0].variation_label or not price:
            continue
        main = group[0]
        if main.price_cents == price:
            same += 1
            continue
        ref = refs.get(item_id)
        if ref is None:
            ref = PriceReference(channel=Channel.ML, item_id=item_id, checked_at=utcnow(), title=main.title,
                                 product_id=main.product_id, is_demo=False)
            db.add(ref)
            db.flush()
        ref.current_cents = ref.listed_cents = main.price_cents
        for old in db.scalars(select(Action).where(
                Action.type == ActionType.UPDATE_PRICE, Action.target_id == str(ref.id),
                Action.status.in_([ActionStatus.PENDING, ActionStatus.FAILED]))):
            actions.reject(db, old, actor=actor, reason="Substituída pela planilha do ML")
        actions.propose(db, agent_slug=None, type=ActionType.UPDATE_PRICE, channel=Channel.ML,
                        target_type="anuncio", target_id=ref.id,
                        payload={"price_cents": price, "old_cents": main.price_cents, "item_id": item_id},
                        topic="massa", reason="Planilha do ML: preço da planilha, enviado direto pelo painel.")
        created += 1
    return created, same
