"""Promoções do Mercado Livre (central de promoções). Só LEITURA: entrar ou sair de uma campanha
continua no Mercado Livre (ou, no futuro, como Ação proposta com aprovação).

Fonte: /seller-promotions (ver app/integrations/mercadolivre/client.py).
"""

from datetime import datetime

from sqlalchemy import JSON, BigInteger, DateTime, Float, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, TimestampMixin
from app.models.company import CompanyScoped


class Promotion(CompanyScoped, TimestampMixin, Base):
    """Uma campanha/convite do Mercado Livre para a loja."""

    __tablename__ = "promotions"
    __table_args__ = (UniqueConstraint("company_id", "channel", "external_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    channel: Mapped[str] = mapped_column(String(20), index=True)
    external_id: Mapped[str] = mapped_column(String(64))  # ex.: P-MLB1806015
    type: Mapped[str] = mapped_column(String(40))  # DEAL, MARKETPLACE_CAMPAIGN, SMART…
    status: Mapped[str | None] = mapped_column(String(20), nullable=True)  # started, pending…
    name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    start_date: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finish_date: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    deadline_date: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)  # prazo para aceitar
    benefits: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    checked_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    is_demo: Mapped[bool] = mapped_column(default=False)


class PromotionItem(CompanyScoped, TimestampMixin, Base):
    """Um anúncio dentro de uma campanha: convidado (candidate), agendado (pending) ou participando (started)."""

    __tablename__ = "promotion_items"
    __table_args__ = (UniqueConstraint("company_id", "promotion_id", "item_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    promotion_id: Mapped[str] = mapped_column(String(64), index=True)  # Promotion.external_id
    item_id: Mapped[str] = mapped_column(String(32), index=True)
    status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    price_cents: Mapped[int | None] = mapped_column(BigInteger, nullable=True)  # preço na campanha
    original_price_cents: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    suggested_cents: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    min_cents: Mapped[int | None] = mapped_column(BigInteger, nullable=True)  # maior desconto permitido
    max_cents: Mapped[int | None] = mapped_column(BigInteger, nullable=True)  # menor desconto permitido
    meli_pct: Mapped[float | None] = mapped_column(Float, nullable=True)  # parte do desconto paga pelo ML
    seller_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    boost_cents: Mapped[int | None] = mapped_column(BigInteger, nullable=True)  # desconto nos custos por venda
    offer_id: Mapped[str | None] = mapped_column(String(80), nullable=True)  # oferta (co-participação: para sair)
    checked_at: Mapped[datetime] = mapped_column(DateTime)
    is_demo: Mapped[bool] = mapped_column(default=False)
