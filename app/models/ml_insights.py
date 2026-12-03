"""Leituras do Mercado Livre por anúncio: disputa do catálogo e estoque no Full. Só LEITURA.

- CatalogCompetition: GET /items/{id}/price_to_win?version=v2 (doc. oficial "Competição",
  https://developers.mercadolivre.com.br/pt-br/concorrencia-em-catalogo, texto colado pelo
  usuário em 03/12/2026).
- FullStock: GET /inventories/{inventory_id}/stock/fulfillment (doc. oficial "Envios Fulfillment",
  https://developers.mercadolivre.com.br/pt-br/envios-fulfillment, texto colado pelo usuário em
  03/12/2026). O estoque do Full é do Mercado Livre: o painel só mostra e avisa, não altera.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, DateTime, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, TimestampMixin
from app.models.company import CompanyScoped


class CatalogCompetition(CompanyScoped, TimestampMixin, Base):
    __tablename__ = "catalog_competitions"
    __table_args__ = (UniqueConstraint("company_id", "item_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    item_id: Mapped[str] = mapped_column(String(32))  # meu anúncio de catálogo
    title: Mapped[str | None] = mapped_column(String(255), nullable=True)
    catalog_product_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    status: Mapped[str | None] = mapped_column(String(30), nullable=True)  # winning | competing | sharing_first_place | listed
    previous_status: Mapped[str | None] = mapped_column(String(30), nullable=True)
    price_cents: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    price_to_win_cents: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    winner_item_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    winner_price_cents: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    visit_share: Mapped[str | None] = mapped_column(String(20), nullable=True)  # maximum | medium | minimum
    sharing: Mapped[int | None] = mapped_column(nullable=True)  # competitors_sharing_first_place
    reasons: Mapped[list[Any]] = mapped_column(JSON, default=list)
    boosts: Mapped[list[Any]] = mapped_column(JSON, default=list)  # [{id, status}]
    checked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    status_changed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    error: Mapped[str | None] = mapped_column(String(200), nullable=True)
    is_demo: Mapped[bool] = mapped_column(default=False)


class FullStock(CompanyScoped, TimestampMixin, Base):
    __tablename__ = "full_stocks"
    __table_args__ = (UniqueConstraint("company_id", "inventory_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    inventory_id: Mapped[str] = mapped_column(String(32))
    item_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    variation_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    title: Mapped[str | None] = mapped_column(String(255), nullable=True)
    total: Mapped[int] = mapped_column(default=0)
    available: Mapped[int] = mapped_column(default=0)
    not_available: Mapped[int] = mapped_column(default=0)
    detail: Mapped[list[Any]] = mapped_column(JSON, default=list)  # [{status, quantity, conditions?}]
    checked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    error: Mapped[str | None] = mapped_column(String(200), nullable=True)
    is_demo: Mapped[bool] = mapped_column(default=False)
