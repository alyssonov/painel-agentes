"""Imposto por estado — leitura do Olist. Só LEITURA (GET /info e GET /notas/{id}/xml).

- Dados fiscais da empresa (CNPJ, estado, regime tributário), uma vez por dia, na regra da loja
  "empresa_fiscal".
- Impostos destacados em cada nota de venda (ICMS, DIFAL + FCP do destino, PIS/Cofins e o estado
  do comprador), aos poucos: MAX_PER_RUN notas por rodada, das últimas DAYS dias.
"""

import logging
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.integrations.errors import TemporaryError
from app.integrations.olist.client import OlistClient
from app.integrations.olist.nfe_xml import parse_taxes
from app.models import Invoice
from app.services.store_settings import get_setting, set_setting

logger = logging.getLogger("sync.olist.impostos")

DAYS = 90
MAX_PER_RUN = 40
READABLE = (2, 6, 7)  # Emitida, Autorizada, Emitida (DANFE)
REGIMES = {1: "simples", 2: "simples_excesso", 3: "normal", 4: "mei"}


def sync_company_fiscal(db: Session, client: OlistClient, started: datetime) -> bool:
    """Guarda CNPJ, estado e regime da empresa (uma vez por dia)."""
    current = get_setting(db, "empresa_fiscal") or {}
    if current.get("read_at") and current["read_at"][:10] == started.date().isoformat():
        return False
    info = client.get_company_info()
    if not info:
        return False
    address = info.get("enderecoEmpresa") or {}
    try:
        code = int(info.get("regimeTributario")) if info.get("regimeTributario") is not None else None
    except (TypeError, ValueError):
        code = None
    set_setting(db, "empresa_fiscal", {
        "cnpj": info.get("cpfCnpj") or "", "uf": (address.get("uf") or "").upper()[:2],
        "regime": REGIMES.get(code), "read_at": started.isoformat(timespec="seconds"),
    })
    db.commit()
    return True


def sync_invoice_taxes(db: Session, client: OlistClient, started: datetime) -> int:
    pending = list(db.scalars(select(Invoice).where(
        Invoice.taxes_read_at.is_(None), Invoice.status_code.in_(READABLE),
        Invoice.issued_at >= started - timedelta(days=DAYS)).order_by(Invoice.issued_at.desc()).limit(MAX_PER_RUN)))
    read = 0
    for invoice in pending:
        try:
            xml = client.get_invoice_xml(invoice.olist_id)
        except TemporaryError as exc:
            logger.warning("Olist pediu pausa nos impostos das notas (%s); continua na próxima.", exc)
            break
        if not xml and invoice.issued_at and started - invoice.issued_at < timedelta(days=2):
            continue  # XML ainda não disponível: tenta na próxima rodada
        taxes = parse_taxes(xml)
        invoice.taxes_read_at = started
        if taxes:
            invoice.dest_uf = taxes["dest_uf"]
            invoice.icms_cents, invoice.difal_cents = taxes["icms"], taxes["difal"]
            invoice.pis_cofins_cents = taxes["pis_cofins"]
            if taxes["total"]:
                invoice.total_cents = taxes["total"]
            read += 1
        db.commit()
    return read
