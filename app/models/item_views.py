"""Visitas dos anúncios: uma foto por dia do contador de visitas de cada anúncio. Só leitura.

Os marketplaces informam as visitas ACUMULADAS do anúncio (Shopee: "views" desde sempre). Com
uma foto por dia, as visitas de um período = foto de hoje − foto do começo do período.
"""

from datetime import date

from sqlalchemy import BigInteger, Date, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, TimestampMixin
from app.models.company import CompanyScoped


class ItemViews(CompanyScoped, TimestampMixin, Base):
    __tablename__ = "item_views"
    __table_args__ = (UniqueConstraint("company_id", "channel", "item_id", "day"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    channel: Mapped[str] = mapped_column(String(20), index=True)
    item_id: Mapped[str] = mapped_column(String(32), index=True)  # anúncio "pai"
    day: Mapped[date] = mapped_column(Date, index=True)  # dia no fuso da loja
    views: Mapped[int] = mapped_column(BigInteger, default=0)  # visitas acumuladas até este dia
