"""Anúncios nos marketplaces — espelho SOMENTE LEITURA (estoque, preço, SKU).

Um anúncio com variações (cor, tamanho...) vira uma linha por variação, cada
uma com o seu SKU e estoque, para comparar com o produto certo do Olist.
"""

from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, Integer, String, UniqueConstraint, false
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, TimestampMixin
from app.models.company import CompanyScoped


class Listing(CompanyScoped, TimestampMixin, Base):
    __tablename__ = "listings"
    __table_args__ = (UniqueConstraint("company_id", "channel", "external_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    channel: Mapped[str] = mapped_column(String(20), index=True)
    # Id do anúncio (ex.: "MLB123") ou "MLB123-<variação>" quando é uma variação.
    external_id: Mapped[str] = mapped_column(String(64))
    item_id: Mapped[str] = mapped_column(String(32), index=True)  # anúncio "pai"
    sku: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    product_id: Mapped[int | None] = mapped_column(ForeignKey("products.id", ondelete="SET NULL"),
                                                   nullable=True, index=True)
    title: Mapped[str] = mapped_column(String(255))
    brand: Mapped[str | None] = mapped_column(String(80), nullable=True)  # atributo "Marca" (BRAND) do ML
    variation_label: Mapped[str | None] = mapped_column(String(120), nullable=True)
    price_cents: Mapped[int] = mapped_column(BigInteger, default=0)
    available_quantity: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(20))  # active | paused | closed...
    # Estoque no armazém do marketplace (ex.: Mercado Livre Full): não é comparado com o Olist.
    fulfillment: Mapped[bool] = mapped_column(default=False)
    catalog_listing: Mapped[bool] = mapped_column(default=False, server_default=false())  # anúncio de catálogo (ML)
    category_id: Mapped[str | None] = mapped_column(String(32), nullable=True)  # categoria do ML (para tendências)
    inventory_id: Mapped[str | None] = mapped_column(String(32), nullable=True)  # código do estoque no Full (ML)
    permalink: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Miniatura do anúncio (só https, de um servidor de imagens do marketplace — app/core/images.py).
    thumbnail: Mapped[str | None] = mapped_column(String(300), nullable=True)
    # Shopee: estoque por lugar (stock_info_v2). full_quantity = soma de shopee_stock (armazém da
    # Shopee, o "Full"); seller_quantity = soma de seller_stock (com a loja); reserved_quantity =
    # summary_info.total_reserved_stock (reservado para promoção). Vazio no Mercado Livre.
    full_quantity: Mapped[int | None] = mapped_column(Integer, nullable=True)
    seller_quantity: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reserved_quantity: Mapped[int | None] = mapped_column(Integer, nullable=True)
    synced_at: Mapped[datetime] = mapped_column(DateTime)
