"""Imposto por estado: a % de imposto sobre o preço para cada estado do comprador e a média
ponderada pelas vendas da loja — o número para usar na Precificação. Só leitura (e a regra da loja).

Venda para consumidor final (pessoa física) — pesquisa de 03/12/2026 (fontes no fim):
- Simples Nacional: a mesma % para todos os estados = alíquota efetiva do Anexo I (comércio) pelo
  faturamento dos últimos 12 meses (RBT12). DIFAL em geral não é devido (STF, ADI 5464 — liminar).
- Lucro Real / Presumido:
    dentro do estado:  ICMS = alíquota interna do estado (+ FCP) — ou a carga do benefício, se houver;
    para outro estado: ICMS = interestadual (7% ou 12%; 4% importados) — ou a carga do benefício
                       (TARE/TTD/Compete só reduzem a parte do SEU estado) — + DIFAL do destino
                       (alíquota interna do destino + FCP − interestadual, "base única");
    PIS/Cofins sobre (preço − ICMS) (STF, Tema 69). Lucro Real: 9,25% menos créditos (produtos com
    PIS/Cofins monofásico — muitas autopeças, Lei 10.485/2002 — têm 0% na revenda);
    Presumido: 3,65%. IRPJ/CSLL ficam fora: no Lucro Real incidem sobre o lucro, não sobre o preço.
- A conta com as notas reais (ICMS, DIFAL + FCP e PIS/Cofins destacados, lidos do XML no Olist)
  mostra onde a tabela está diferente da realidade. O benefício não aparece na nota.

Fontes: STF (noticias.stf.jus.br, ICMS-Difal e LC 190/2022), Senado (Anexo I da LC 123/2006),
NCM Brasil / Brasil Indicadores / Barbieri Advogados (alíquotas 2026), Tactus (TTD 478), Confaz
(Protocolo ICMS 41/08, autopeças). A tabela é editável no painel: confira com a contabilidade.
"""

from dataclasses import dataclass, field
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.db import utcnow
from app.models import Invoice, Order
from app.models.enums import KanbanStatus
from app.services.states import NAMES
from app.services.store_settings import get_setting, set_setting

KEY = "imposto_estado"
SOURCE = "Alíquotas internas 2026: NCM Brasil, Brasil Indicadores e Barbieri Advogados (consultado em 03/12/2026)"
# Alíquota interna geral (modal) e FCP geral de cada estado, em %. FCP só onde vale para a maioria
# dos produtos (nos outros estados depende do produto: ajuste aqui se as notas mostrarem diferente).
RATES: dict[str, tuple[float, float]] = {
    "AC": (19, 0), "AL": (20.5, 0), "AP": (18, 0), "AM": (20, 0), "BA": (20.5, 0), "CE": (20, 0),
    "DF": (20, 0), "ES": (17, 0), "GO": (19, 0), "MA": (23, 0), "MT": (17, 0), "MS": (17, 0),
    "MG": (18, 0), "PA": (19, 0), "PB": (20, 0), "PR": (19.5, 0), "PE": (20.5, 0), "PI": (22.5, 0),
    "RJ": (20, 2), "RN": (20, 0), "RS": (17, 0), "RO": (19.5, 0), "RR": (20, 0), "SC": (17, 0),
    "SP": (18, 0), "SE": (19, 1), "TO": (20, 0),
}
# Saída do Sul/Sudeste (menos ES) para Norte, Nordeste, Centro-Oeste e ES: interestadual de 7%.
SOUTH_SOUTHEAST = {"SP", "RJ", "MG", "PR", "SC", "RS"}
REGIMES = [("real", "Lucro Real"), ("presumido", "Lucro Presumido"), ("simples", "Simples Nacional")]
PIS_COFINS_DEFAULT = {"real": 9.25, "presumido": 3.65, "simples": 0.0}
# Simples Nacional, Anexo I (comércio): (até RBT12 em R$, alíquota nominal %, parcela a deduzir R$).
SIMPLES_ANEXO_I = [(180_000, 4.0, 0), (360_000, 7.3, 5_940), (720_000, 9.5, 13_860),
                   (1_800_000, 10.7, 22_500), (3_600_000, 14.3, 87_300), (4_800_000, 19.0, 378_000)]
SALES_DAYS = 90
MIN_INVOICES = 5  # notas de um estado para confiar no número real dele


@dataclass
class TaxConfig:
    regime: str = "real"
    origin: str = ""
    benefit: bool = False
    benefit_inter: float = 0.0  # carga do benefício nas vendas para outros estados (%)
    benefit_intra: float | None = None  # carga nas vendas dentro do estado (%); None = sem benefício
    pis_cofins: float = 9.25
    imported: bool = False  # produtos importados: interestadual de 4%
    rates: dict[str, list[float]] = field(default_factory=dict)  # ajustes da tabela {UF: [interna, fcp]}
    cnpj: str = ""  # CNPJ da empresa (do Olist ou digitado), para conferir com o contador o benefício

    def rate(self, uf: str) -> tuple[float, float]:
        custom = self.rates.get(uf)
        return (float(custom[0]), float(custom[1])) if custom else RATES[uf]


def load_config(db: Session) -> TaxConfig:
    raw = get_setting(db, KEY) or {}
    company = get_setting(db, "empresa_fiscal") or {}
    regime = raw.get("regime") or {"simples": "simples", "simples_excesso": "simples", "mei": "simples"}.get(
        company.get("regime") or "", "real")
    cfg = TaxConfig(regime=regime, origin=raw.get("origin") or company.get("uf") or "",
                    cnpj=raw.get("cnpj") or company.get("cnpj") or "")
    cfg.benefit = bool(raw.get("benefit"))
    cfg.benefit_inter = float(raw.get("benefit_inter") or 0)
    cfg.benefit_intra = float(raw["benefit_intra"]) if raw.get("benefit_intra") not in (None, "") else None
    cfg.pis_cofins = float(raw["pis_cofins"]) if raw.get("pis_cofins") is not None else PIS_COFINS_DEFAULT[regime]
    cfg.imported = bool(raw.get("imported"))
    cfg.rates = {k: v for k, v in (raw.get("rates") or {}).items() if k in RATES}
    return cfg


def save_config(db: Session, cfg: TaxConfig) -> None:
    set_setting(db, KEY, {"regime": cfg.regime, "origin": cfg.origin, "benefit": cfg.benefit,
                          "benefit_inter": cfg.benefit_inter, "benefit_intra": cfg.benefit_intra,
                          "pis_cofins": cfg.pis_cofins, "imported": cfg.imported, "rates": cfg.rates,
                          "cnpj": cfg.cnpj})


def format_cnpj(text: str) -> str:
    """Só números, no formato 00.000.000/0000-00 (14 dígitos); senão, vazio."""
    digits = "".join(ch for ch in text or "" if ch.isdigit())
    if len(digits) != 14:
        return ""
    return f"{digits[:2]}.{digits[2:5]}.{digits[5:8]}/{digits[8:12]}-{digits[12:]}"


def interstate_rate(origin: str, dest: str, imported: bool = False) -> float:
    if imported:
        return 4.0
    return 7.0 if origin in SOUTH_SOUTHEAST and dest not in SOUTH_SOUTHEAST else 12.0


def simples_rate(rbt12_cents: int) -> float:
    """Alíquota efetiva do Simples (Anexo I) para o faturamento dos últimos 12 meses."""
    rbt12 = rbt12_cents / 100
    if rbt12 <= 0:
        return SIMPLES_ANEXO_I[0][1]
    for limit, nominal, deduct in SIMPLES_ANEXO_I:
        if rbt12 <= limit:
            return (rbt12 * nominal / 100 - deduct) / rbt12 * 100
    limit, nominal, deduct = SIMPLES_ANEXO_I[-1]
    return (rbt12 * nominal / 100 - deduct) / rbt12 * 100


@dataclass
class StateTax:
    uf: str
    internal: float
    fcp: float
    interstate: float | None  # None = venda dentro do estado
    origin_part: float  # ICMS que fica no seu estado (ou a carga do benefício)
    difal: float  # DIFAL + FCP para o estado do comprador
    pis_cofins: float
    benefit_applied: bool = False  # a parte do seu estado veio do benefício (não aparece na nota)
    share: float = 0.0  # % do faturamento da loja (últimos 90 dias)
    revenue: int = 0
    # Pelas notas reais
    invoices: int = 0
    real_icms: float | None = None  # ICMS próprio destacado (sem benefício)
    real_difal: float | None = None
    real_pis_cofins: float | None = None

    @property
    def name(self) -> str:
        return NAMES[self.uf]

    @property
    def icms(self) -> float:
        return self.origin_part + self.difal

    @property
    def total(self) -> float:
        return self.icms + self.pis_cofins

    @property
    def real_total(self) -> float | None:
        """Carga real: parte do seu estado (benefício, ou o ICMS da nota) + DIFAL e PIS/Cofins das notas."""
        if self.invoices < MIN_INVOICES or self.real_difal is None:
            return None
        origin = self.origin_part if self.benefit_applied else (self.real_icms or 0)
        return origin + self.real_difal + (self.real_pis_cofins or 0)

    @property
    def difal_gap(self) -> float | None:
        """Diferença entre o DIFAL das notas e o da tabela (pontos percentuais)."""
        if self.invoices < MIN_INVOICES or self.real_difal is None or self.interstate is None:
            return None
        return self.real_difal - self.difal

    @property
    def used(self) -> float:
        return self.real_total if self.real_total is not None else self.total


def state_tax(cfg: TaxConfig, dest: str, simples: float | None = None) -> StateTax:
    internal, fcp = cfg.rate(dest)
    if cfg.regime == "simples":
        return StateTax(dest, internal, fcp, None if dest == cfg.origin else 0.0, simples or 0.0, 0.0, 0.0)
    if dest == cfg.origin:
        own = internal + fcp
        if cfg.benefit and cfg.benefit_intra is not None:
            own = cfg.benefit_intra
        icms, inter, difal = own, None, 0.0
        origin_part, applied = own, bool(cfg.benefit and cfg.benefit_intra is not None)
    else:
        inter = interstate_rate(cfg.origin, dest, cfg.imported) if cfg.origin else 12.0
        origin_part, applied = (cfg.benefit_inter, True) if cfg.benefit else (inter, False)
        difal = max(0.0, internal + fcp - inter)
        icms = origin_part + difal
    pis_cofins = cfg.pis_cofins * (1 - icms / 100)
    return StateTax(dest, internal, fcp, inter, origin_part, difal, pis_cofins, benefit_applied=applied)


@dataclass
class TaxView:
    cfg: TaxConfig
    rows: list[StateTax]
    average_table: float | None  # média ponderada só pela tabela
    average: float | None  # recomendada: notas reais onde houver, tabela no resto
    simples_rate: float | None = None
    rbt12_cents: int = 0
    invoices_read: int = 0
    company: dict = field(default_factory=dict)


def tax_view(db: Session, *, demo: bool = False) -> TaxView:
    cfg = load_config(db)
    if demo and not cfg.origin:
        cfg.origin = "SP"  # loja fictícia da simulação
    now = utcnow()
    rbt12 = int(db.scalar(select(func.coalesce(func.sum(Order.items_total_cents), 0)).where(
        Order.is_demo.is_(demo), Order.ordered_at >= now - timedelta(days=365),
        Order.kanban_status != KanbanStatus.CANCELLED)) or 0)
    simples = simples_rate(rbt12) if cfg.regime == "simples" else None
    rows = {uf: state_tax(cfg, uf, simples) for uf in RATES}
    sales = dict(db.execute(select(Order.state_uf, func.sum(Order.items_total_cents)).where(
        Order.is_demo.is_(demo), Order.state_uf.is_not(None), Order.ordered_at >= now - timedelta(days=SALES_DAYS),
        Order.kanban_status != KanbanStatus.CANCELLED).group_by(Order.state_uf)).all())
    total_sales = sum(int(v or 0) for uf, v in sales.items() if uf in rows)
    for uf, value in sales.items():
        if uf in rows and total_sales:
            rows[uf].revenue = int(value or 0)
            rows[uf].share = rows[uf].revenue / total_sales * 100
    read = 0
    if not demo:
        for uf, n, total, icms, difal, pc in db.execute(select(
                Invoice.dest_uf, func.count(), func.sum(Invoice.total_cents), func.sum(Invoice.icms_cents),
                func.sum(Invoice.difal_cents), func.sum(Invoice.pis_cofins_cents)).where(
                Invoice.taxes_read_at.is_not(None), Invoice.dest_uf.is_not(None),
                Invoice.issued_at >= now - timedelta(days=SALES_DAYS)).group_by(Invoice.dest_uf)).all():
            if uf not in rows or not total:
                continue
            r = rows[uf]
            r.invoices, read = int(n), read + int(n)
            r.real_icms = (icms or 0) / total * 100
            r.real_difal = (difal or 0) / total * 100
            r.real_pis_cofins = (pc or 0) / total * 100
    weighted = [r for r in rows.values() if r.share] if (cfg.origin or cfg.regime == "simples") else []
    average_table = sum(r.total * r.share for r in weighted) / 100 if weighted else None
    average = sum(r.used * r.share for r in weighted) / 100 if weighted else None
    ordered = sorted(rows.values(), key=lambda r: (-r.share, r.uf))
    return TaxView(cfg, ordered, average_table, average, simples, rbt12, read, get_setting(db, "empresa_fiscal") or {})
