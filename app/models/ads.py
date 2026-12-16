"""Mercado Ads (Product Ads do Mercado Livre) — números lidos da API oficial, só leitura.

O painel NÃO cria, pausa nem muda campanhas: só guarda investimento, receita e
vendas para mostrar o retorno e descontar a publicidade do lucro (DRE).
"""

from datetime import date

from sqlalchemy import BigInteger, Boolean, Date, Float, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, TimestampMixin
from app.models.company import CompanyScoped


class AdsMetricsMixin:
    """Números do período: investimento, receita gerada pelos anúncios e vendas."""

    cost_cents: Mapped[int] = mapped_column(BigInteger, default=0)  # investimento
    revenue_cents: Mapped[int] = mapped_column(BigInteger, default=0)  # total_amount (direta + indireta)
    direct_cents: Mapped[int] = mapped_column(BigInteger, default=0)
    clicks: Mapped[int] = mapped_column(Integer, default=0)
    prints: Mapped[int] = mapped_column(Integer, default=0)
    units: Mapped[int] = mapped_column(Integer, default=0)  # unidades vendidas por publicidade
    sales: Mapped[int] = mapped_column(Integer, default=0)  # vendas por publicidade (advertising_items_quantity)


class AdCampaign(AdsMetricsMixin, CompanyScoped, TimestampMixin, Base):
    """Campanha, com os números dos últimos `period_days` dias."""

    __tablename__ = "ad_campaigns"
    __table_args__ = (UniqueConstraint("company_id", "campaign_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    campaign_id: Mapped[str] = mapped_column(String(32))
    name: Mapped[str] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(20))  # active | paused
    strategy: Mapped[str | None] = mapped_column(String(30), nullable=True)
    budget_cents: Mapped[int] = mapped_column(BigInteger, default=0)  # orçamento médio diário
    roas_target: Mapped[float | None] = mapped_column(Float, nullable=True)
    period_days: Mapped[int] = mapped_column(Integer, default=30)


class AdDaily(AdsMetricsMixin, CompanyScoped, TimestampMixin, Base):
    """Números de uma campanha num dia (dia no fuso da loja, como o Mercado Livre informa)."""

    __tablename__ = "ad_daily"
    __table_args__ = (UniqueConstraint("company_id", "campaign_id", "day"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    campaign_id: Mapped[str] = mapped_column(String(32), index=True)
    day: Mapped[date] = mapped_column(Date, index=True)
    # ml = Mercado Ads (por campanha); shopee = Shopee Ads (loja toda, campaign_id "shopee").
    channel: Mapped[str] = mapped_column(String(20), default="ml", server_default="ml", index=True)


class AdGroup(AdsMetricsMixin, CompanyScoped, TimestampMixin, Base):
    """Anúncio patrocinado (Ad Group: um anúncio, uma família de variações ou um produto de catálogo)."""

    __tablename__ = "ad_groups"
    __table_args__ = (UniqueConstraint("company_id", "ad_group_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    ad_group_id: Mapped[str] = mapped_column(String(32))
    external_id: Mapped[str | None] = mapped_column(String(64), nullable=True)  # item, família ou catálogo
    group_type: Mapped[str | None] = mapped_column(String(20), nullable=True)  # ITEM | FAMILY | CATALOG
    title: Mapped[str] = mapped_column(String(255))
    campaign_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    thumbnail: Mapped[str | None] = mapped_column(String(300), nullable=True)
    period_days: Mapped[int] = mapped_column(Integer, default=30)


class AdsBilling(CompanyScoped, TimestampMixin, Base):
    """Publicidade cobrada na fatura do Mercado Livre, por período de faturamento (Relatório do ano).

    As métricas do Product Ads só voltam 90 dias; a fatura (API de faturamento) traz o
    encargo "Campanhas de publicidade - Product Ads" (tipo PADS) dos últimos 12 períodos.
    Os períodos não são meses do calendário (ex.: dia 19 a dia 18): o relatório divide o
    valor pelos dias do período.
    """

    __tablename__ = "ads_billing"
    __table_args__ = (UniqueConstraint("company_id", "channel", "period_key"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    channel: Mapped[str] = mapped_column(String(20), default="ml")
    period_key: Mapped[str] = mapped_column(String(10))  # chave do período na fatura (AAAA-MM-DD)
    date_from: Mapped[date] = mapped_column(Date)
    date_to: Mapped[date] = mapped_column(Date)
    cost_cents: Mapped[int] = mapped_column(BigInteger, default=0)  # PADS cobrado − PADS devolvido
    closed: Mapped[bool] = mapped_column(Boolean, default=False)  # período fechado (não muda mais)
