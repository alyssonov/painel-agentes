"""Vendas do ano lidas direto do Mercado Livre e da Shopee (Relatório do ano).

O Olist não guarda o ano inteiro de pedidos, então o Relatório do ano busca as vendas
nos próprios marketplaces (só leitura) e guarda aqui uma linha por pedido do marketplace.
Não substitui os pedidos do Olist (`orders`): serve só para o relatório anual.
"""

from datetime import datetime

from sqlalchemy import JSON, BigInteger, DateTime, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, TimestampMixin
from app.models.company import CompanyScoped


class YearSale(CompanyScoped, TimestampMixin, Base):
    __tablename__ = "year_sales"
    __table_args__ = (UniqueConstraint("company_id", "channel", "order_ref"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    channel: Mapped[str] = mapped_column(String(20), index=True)
    order_ref: Mapped[str] = mapped_column(String(64))  # número do pedido no marketplace
    pack_ref: Mapped[str] = mapped_column(String(64))  # pacote (ML: vários pedidos = 1 venda); senão = order_ref
    sold_at: Mapped[datetime] = mapped_column(DateTime, index=True)  # UTC
    status: Mapped[str] = mapped_column(String(30), default="")
    revenue_cents: Mapped[int] = mapped_column(BigInteger, default=0)  # preço × quantidade dos itens
    units: Mapped[int] = mapped_column(Integer, default=0)
    fee_cents: Mapped[int | None] = mapped_column(BigInteger, nullable=True)  # tarifa do marketplace
    # Frete pago pela loja. ML: por envio (shipment_id), lido aos poucos; Shopee: do escrow.
    shipment_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    shipping_cents: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    net_cents: Mapped[int | None] = mapped_column(BigInteger, nullable=True)  # Shopee: valor a receber
    # Itens: [{"item_id", "variation_id", "sku", "title", "qty", "price_cents"}]
    items: Mapped[list] = mapped_column(JSON, default=list)
