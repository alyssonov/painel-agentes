"""Correção de preço: o passo da semana que a pessoa já fez (caixinha marcada) em cada anúncio."""

from datetime import date, datetime

from sqlalchemy import BigInteger, Date, DateTime, ForeignKey, Integer, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, TimestampMixin
from app.models.company import CompanyScoped


class PriceFix(CompanyScoped, TimestampMixin, Base):
    __tablename__ = "price_fixes"
    __table_args__ = (UniqueConstraint("company_id", "listing_id", "week"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    listing_id: Mapped[int] = mapped_column(Integer, ForeignKey("listings.id", ondelete="CASCADE"), index=True)
    week: Mapped[date] = mapped_column(Date, index=True)  # segunda-feira da semana
    target_cents: Mapped[int] = mapped_column(BigInteger)  # preço do passo desta semana
    done_by: Mapped[int | None] = mapped_column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    done_at: Mapped[datetime] = mapped_column(DateTime)
