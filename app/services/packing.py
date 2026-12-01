"""Conferência de embalagem com leitor de código de barras.

1. Bipa a etiqueta (ou digita o nº do pedido): o painel acha o pedido pelo nº no marketplace,
   pelo nº no Olist ou pelo nº do envio (o código de barras da etiqueta do Mercado Livre).
2. Bipa cada produto: vale o SKU ou um código de barras já aprendido. Código desconhecido: a
   pessoa diz qual produto é (uma vez) e o painel guarda no cadastro complementar.
3. Tudo certo: fica registrado no Histórico ("conferencia.ok"), com quem conferiu.

Nada muda no pedido, no Olist nem no marketplace. Leitores de código de barras comuns
funcionam como um teclado (digitam o código e apertam Enter): não precisa de integração.
"""

from dataclasses import dataclass

from sqlalchemy import or_, select
from sqlalchemy.orm import Session, selectinload

from app.models import AuditLog, Order, Product, ProductExtra, Shipment
from app.models.enums import CHANNEL_LABELS, Channel
from app.services.search import normalize


def compact(text: str | None) -> str:
    """Forma de comparar códigos: sem acento, minúsculas, só letras e números ("CAP-DELTA" = "capdelta")."""
    return normalize(text).replace(" ", "")


def clean_code(code: str | None) -> str:
    return "".join((code or "").split())[:64]


def find_order(db: Session, code: str) -> Order | None:
    code = clean_code(code)
    if not code:
        return None
    stmt = select(Order).options(selectinload(Order.items)).order_by(Order.ordered_at.desc())
    order = db.scalar(stmt.where(or_(Order.external_id == code, Order.olist_number == code)))
    if order is None:
        ship = db.scalar(select(Shipment).where(Shipment.shipment_id == code))
        if ship is not None:
            order = db.scalar(stmt.where(Order.channel == ship.channel, Order.external_id == ship.order_ref))
    return order


def _codes(db: Session, product_ids: list[int]) -> dict[int, list[str]]:
    out = {pid: [] for pid in product_ids}
    for extra in db.scalars(select(ProductExtra).where(ProductExtra.product_id.in_(product_ids))):
        out[extra.product_id] = list(extra.barcodes or [])
    return out


def order_payload(db: Session, order: Order) -> dict:
    """O que precisa ir na caixa (para a tela de conferência)."""
    lines: dict[str, dict] = {}
    pids = [i.product_id for i in order.items if i.product_id]
    codes = _codes(db, pids)
    products = {p.id: p for p in db.scalars(select(Product).where(Product.id.in_(pids)))} if pids else {}
    for item in order.items:
        key = str(item.product_id or item.sku or item.title)
        line = lines.setdefault(key, {"chave": key, "produto_id": item.product_id, "sku": item.sku or "",
                                      "sku_c": compact(item.sku),
                                      "nome": products[item.product_id].name if item.product_id in products
                                      else item.title, "qtd": 0,
                                      "codigos": [compact(c) for c in codes.get(item.product_id, [])]})
        line["qtd"] += int(item.quantity or 0)
    last = db.scalar(select(AuditLog).where(AuditLog.event == "conferencia.ok", AuditLog.target_type == "pedido",
                                            AuditLog.target_id == str(order.id)).order_by(AuditLog.id.desc()))
    try:
        channel = CHANNEL_LABELS[Channel(order.channel)]
    except ValueError:
        channel = order.channel
    return {"pedido_id": order.id, "numero": order.external_id, "canal": channel, "linhas": list(lines.values()),
            "ja_conferido": last.at.isoformat() if last else None}


def learn_code(db: Session, product: Product, code: str) -> bool:
    """Guarda um código de barras no cadastro complementar do produto. True se era novo."""
    from app.services.products import extra_for

    code = clean_code(code)
    if not code:
        return False
    # o mesmo código não pode apontar para dois produtos
    for other in db.scalars(select(ProductExtra).where(ProductExtra.product_id != product.id)):
        if code in (other.barcodes or []):
            other.barcodes = [c for c in other.barcodes if c != code]
    extra = extra_for(db, product)
    current = list(extra.barcodes or [])
    if code in current:
        return False
    extra.barcodes = (current + [code])[-20:]
    return True
