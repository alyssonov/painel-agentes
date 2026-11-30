"""Compatibilidade (veículos) dos anúncios, lida do marketplace. Só leitura."""

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, TimestampMixin
from app.models.company import CompanyScoped


class ListingCompat(CompanyScoped, TimestampMixin, Base):
    __tablename__ = "listing_compat"
    __table_args__ = (UniqueConstraint("company_id", "channel", "item_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    channel: Mapped[str] = mapped_column(String(20), index=True)
    item_id: Mapped[str] = mapped_column(String(32), index=True)
    total: Mapped[int] = mapped_column(Integer, default=0)  # veículos compatíveis (detalhe + resumo)
    # Resumo por marca: [{"marca": "Honda", "total": 12}] (inclui as do catálogo do ML).
    brands: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    # Veículos informados pela loja, com nome completo (até 300).
    vehicles: Mapped[list[str]] = mapped_column(JSON, default=list)
    # Shopee: ids dos veículos ({brand_id, model_id, year_id, version_id}) — para copiar entre anúncios.
    vehicle_ids: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, nullable=True)
    incomplete: Mapped[bool] = mapped_column(default=False)  # ML exige e falta (risco de pausa)
    pending: Mapped[bool] = mapped_column(default=False)  # ML tem sugestões para aceitar
    checked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
