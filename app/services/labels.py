"""Etiquetas de envio: junta num PDF só as etiquetas do Mercado Livre e da Shopee.

Mercado Livre (Mercado Envios 2, doc. oficial consultada em 30/11/2026 —
https://developers.mercadolivre.com.br/pt_br/mercado-envios-2, "Imprimir etiquetas de envio"):
  GET /shipment_labels?shipment_ids=1,2&response_type=pdf — até 50 por chamada; só
  modo me2, fora do Full, com status "ready_to_ship" e subestado "ready_to_print"
  (ou "printed", para reimprimir).
Shopee: app/integrations/shopee/labels.py (só pedidos com o envio já organizado).

Imprimir não muda preço, estoque, anúncio nem fala com o comprador; por isso não passa
pelo ActionGateway e funciona também no modo simulação. Cada impressão fica no audit_log.
"""

import io
from collections.abc import Callable
from dataclasses import dataclass, field

from pypdf import PdfReader, PdfWriter
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.integrations.errors import AuthExpired, IntegrationError
from app.integrations.http import LabelNotReady, get_file
from app.models import Shipment
from app.models.enums import Channel

ML_BATCH = 50
ML_PRINTABLE_SUBSTATUS = {"ready_to_print", "printed"}


def can_print(row: Shipment) -> bool:
    """A etiqueta deste envio já pode ser impressa pelo painel?"""
    if row.logistic_type == "fulfillment" or row.status != "ready_to_ship":
        return False
    if row.channel == Channel.ML:
        return row.substatus in ML_PRINTABLE_SUBSTATUS
    if row.channel == Channel.SHOPEE:
        return row.substatus in ("arranged", "printed")  # PROCESSED: envio organizado, com rastreio
    return False


@dataclass
class LabelsResult:
    pdf: bytes | None = None
    printed: list[str] = field(default_factory=list)  # números dos pedidos
    failed: dict[str, str] = field(default_factory=dict)  # pedido → motivo


def merge_pdfs(files: list[bytes]) -> bytes | None:
    if not files:
        return None
    writer = PdfWriter()
    for data in files:
        for page in PdfReader(io.BytesIO(data)).pages:
            writer.add_page(page)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def build_labels(db: Session, shipment_ids: list[int], *, ml_factory: Callable | None = None,
                 shopee_factory: Callable | None = None) -> LabelsResult:
    """Busca as etiquetas dos envios escolhidos (ids da tabela shipments)."""
    result = LabelsResult()
    rows = list(db.scalars(select(Shipment).where(Shipment.id.in_(shipment_ids))))
    files: list[bytes] = []
    ml = [r for r in rows if r.channel == Channel.ML]
    shopee = [r for r in rows if r.channel == Channel.SHOPEE]
    for r in rows:
        if not can_print(r):
            result.failed[r.order_ref] = ("O Mercado Livre ainda não liberou a etiqueta (precisa estar pronta para "
                                          "imprimir)." if r.channel == Channel.ML else
                                          "O envio ainda não foi organizado na Shopee." if r.channel == Channel.SHOPEE
                                          else "Etiqueta só do Mercado Livre e da Shopee.")
    ml = [r for r in ml if can_print(r)]
    shopee = [r for r in shopee if can_print(r)]
    if ml:
        files += _ml_labels(ml, ml_factory, result)
    if shopee:
        files += _shopee_labels(shopee, shopee_factory, result)
    result.pdf = merge_pdfs(files)
    return result


def _ml_labels(rows: list[Shipment], factory, result: LabelsResult) -> list[bytes]:
    from app.core.db import get_sessionmaker
    from app.integrations.mercadolivre.auth import MLTokenProvider
    from app.integrations.mercadolivre.client import MLClient

    make = factory or (lambda: MLClient(MLTokenProvider(get_sessionmaker())))
    files = []
    with make() as client:
        for i in range(0, len(rows), ML_BATCH):
            chunk = rows[i:i + ML_BATCH]
            try:
                files.append(_ml_file(client, chunk))
                result.printed += [r.order_ref for r in chunk]
            except LabelNotReady:
                # Um envio fora do estado certo derruba o lote: tenta um por um.
                for r in chunk:
                    try:
                        files.append(_ml_file(client, [r]))
                        result.printed.append(r.order_ref)
                    except LabelNotReady as exc:
                        result.failed[r.order_ref] = str(exc)
            except AuthExpired:
                raise
            except IntegrationError as exc:
                for r in chunk:
                    result.failed[r.order_ref] = str(exc)
    return files


def _ml_file(client, rows: list[Shipment]) -> bytes:
    return get_file(client, "/shipment_labels",
                    {"shipment_ids": ",".join(r.shipment_id for r in rows), "response_type": "pdf"})


def _shopee_labels(rows: list[Shipment], factory, result: LabelsResult) -> list[bytes]:
    from app.core.db import get_sessionmaker
    from app.integrations.shopee.auth import ShopeeTokenProvider, get_shopee_account
    from app.integrations.shopee.labels import ShopeeLabels

    if factory is None:
        with get_sessionmaker()() as db:
            account = get_shopee_account(db)
            shop = account.external_id if account else None
        if not shop:
            for r in rows:
                result.failed[r.order_ref] = "A Shopee não está conectada."
            return []
        factory = lambda: ShopeeLabels(ShopeeTokenProvider(get_sessionmaker()), shop)  # noqa: E731
    orders = [{"order_sn": r.order_ref, **({"package_number": r.shipment_id} if r.shipment_id != r.order_ref else {})}
              for r in rows]
    files: list[bytes] = []
    with factory() as client:
        for i in range(0, len(orders), 50):
            try:
                got, failed = client.labels_pdf(orders[i:i + 50])
            except AuthExpired:
                raise
            except IntegrationError as exc:
                failed = {o["order_sn"]: str(exc) for o in orders[i:i + 50]}
                got = []
            files += got
            result.failed.update(failed)
            result.printed += [o["order_sn"] for o in orders[i:i + 50] if o["order_sn"] not in failed]
    return files
