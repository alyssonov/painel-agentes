"""Concorrentes de olho: anúncios de outras lojas no Mercado Livre que a pessoa quer acompanhar.

Só LEITURA de anúncio público (GET /items/{id}, doc. oficial "Itens e buscas"). O painel guarda
o último preço visto e o anterior, para avisar quando o concorrente baixa o preço.
"""

from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, TimestampMixin
from app.models.company import CompanyScoped


class CompetitorWatch(CompanyScoped, TimestampMixin, Base):
    __tablename__ = "competitor_watches"
    __table_args__ = (UniqueConstraint("company_id", "item_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    item_id: Mapped[str] = mapped_column(String(32))  # MLB1234567890
    product_id: Mapped[int | None] = mapped_column(ForeignKey("products.id", ondelete="SET NULL"),
                                                   nullable=True, index=True)  # meu produto, para comparar
    title: Mapped[str | None] = mapped_column(String(255), nullable=True)
    seller_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    permalink: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[str | None] = mapped_column(String(20), nullable=True)  # active, paused, closed…
    price_cents: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    previous_price_cents: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    original_price_cents: Mapped[int | None] = mapped_column(BigInteger, nullable=True)  # preço "de" (promoção)
    free_shipping: Mapped[bool | None] = mapped_column(nullable=True)
    full: Mapped[bool | None] = mapped_column(nullable=True)  # shipping.logistic_type == fulfillment
    available: Mapped[int | None] = mapped_column(nullable=True)
    checked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    price_changed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    error: Mapped[str | None] = mapped_column(String(200), nullable=True)
    is_demo: Mapped[bool] = mapped_column(default=False)
