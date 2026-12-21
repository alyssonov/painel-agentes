"""Ficha do produto no Gerente do Ano (Etapa 1 do plano de trocar o Olist, aprovada em 21/12/2026).

Ver docs/PLANO_SUBSTITUIR_OLIST.md. A ficha é importada do Olist uma vez (pela leitura do
detalhe GET /produtos/{id}) e depois é editada no painel. O Olist continua ligado e SEM
nenhuma escrita: a cada leitura, o painel guarda em `olist_data` o que o Olist tem hoje, e a
diferença entre os dois vira aviso na página do produto.

Unidades: peso em gramas e medidas em milímetros (inteiros, sem erro de arredondamento);
a tela mostra kg e cm, como no Olist.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base, TimestampMixin
from app.models.catalog import Product
from app.models.company import CompanyScoped


class ProductRecord(CompanyScoped, TimestampMixin, Base):
    __tablename__ = "product_records"
    __table_args__ = (UniqueConstraint("company_id", "product_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id", ondelete="CASCADE"), index=True)
    name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    unit: Mapped[str | None] = mapped_column(String(10), nullable=True)  # UN, PC, KIT, PAR…
    ncm: Mapped[str | None] = mapped_column(String(10), nullable=True)  # 8 dígitos
    gtin: Mapped[str | None] = mapped_column(String(14), nullable=True)  # código de barras (EAN)
    origin: Mapped[str | None] = mapped_column(String(1), nullable=True)  # 0 a 8 (tabela da Receita)
    category: Mapped[str | None] = mapped_column(String(255), nullable=True)
    weight_net_g: Mapped[int | None] = mapped_column(Integer, nullable=True)
    weight_gross_g: Mapped[int | None] = mapped_column(Integer, nullable=True)
    width_mm: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height_mm: Mapped[int | None] = mapped_column(Integer, nullable=True)
    length_mm: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Composição do kit: [{"sku": "123", "qty": 2}, ...]; vazio = não é kit.
    kit: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    # O que o Olist tinha na última leitura (mesmos campos acima), para comparar.
    olist_data: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    olist_read_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    imported_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    edited_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    product: Mapped[Product] = relationship()
