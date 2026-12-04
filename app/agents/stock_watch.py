"""Agente 3 — Vigia de estoque (somente leitura do Olist; não altera estoque).

- Calcula a média de vendas por dia e prevê quando cada produto acaba.
- Avisa produto esgotado (que vendia) e estoque baixo.
- Avisa divergência entre o estoque do Olist e o mostrado no anúncio
  (anúncios do Mercado Livre Full ficam de fora: o estoque está no armazém deles).
"""

from sqlalchemy.orm import Session, sessionmaker

from app.agents.base import run_agent
from app.agents.config import agent_rules, has_real_data
from app.core.alerts import AlertSpec, sync_alerts
from app.models.enums import AlertSeverity
from app.services.stock import stock_rows
from app.core.text import plural, plural_words

SLUG = "estoque"
MAX_ALERTS = 8  # alertas individuais; o resto vira um resumo (para não poluir a Visão geral)


def _num(value: float) -> str:
    return f"{value:.1f}".replace(".", ",")


def _days(value: float) -> str:
    days = max(1, round(value))
    return f"{days} dia" + ("s" if days > 1 else "")


def build_alerts(rows, max_alerts: int = MAX_ALERTS) -> tuple[list[AlertSpec], int, int]:
    urgent, low, divergent = [], [], []
    for row in rows:
        if row.status == "esgotado":
            urgent.append(AlertSpec(f"esgotado:{row.product_id}", AlertSeverity.CRITICAL,
                                    f"{row.name} está esgotado no Olist",
                                    f"Vendia cerca de {_num(row.avg_daily)} por dia.", "produto"))
        elif row.status == "baixo":
            low.append(AlertSpec(f"baixo:{row.product_id}", AlertSeverity.WARNING,
                                 f"{row.name} acaba em cerca de {_days(row.days_left)}",
                                 f"Restam {plural(row.available, 'unidade')}. Média de "
                                 f"{_num(row.avg_daily)} vendas por dia.", "produto"))
        if row.diverges:
            listing = next(item for item in row.listings if item.diverges)
            divergent.append(AlertSpec(f"divergencia:{row.product_id}", AlertSeverity.WARNING,
                                       f"{row.name}: estoque do Olist ({row.available}) diferente do "
                                       f"{listing.channel_label} ({listing.quantity})",
                                       "Confira a sincronização de estoque do Olist com o anúncio.", "produto"))
    ordered = urgent + low + divergent
    specs = ordered[:max_alerts]
    rest = len(ordered) - len(specs)
    if rest > 0:
        specs.append(AlertSpec("resumo", AlertSeverity.INFO, f"Mais {plural(rest, 'aviso')} de estoque",
                               "Veja a lista completa em Estoque e preços.", "pagina"))
    return specs, len(urgent) + len(low), len(divergent)


CALENDAR_SOURCE = "calendario"


def calendar_alerts(db: Session) -> list[AlertSpec]:
    """Aviso das datas fortes que chegam nas próximas semanas (com o que pode faltar)."""
    from app.core.timeutil import local_today
    from app.services.sales_calendar import LEAD_DAYS, upcoming

    specs = []
    for d in upcoming(db, local_today(), days=LEAD_DAYS):
        short = [i for i in d.last_year if i.short]
        when = "hoje" if d.days_until == 0 else ("amanhã" if d.days_until == 1 else f"em {d.days_until} dias")
        detail = (f"{plural(len(short), 'produto que vendeu', 'produtos que venderam')} bem na mesma época do ano passado "
                  f"e {plural_words(len(short), 'pode', 'podem')} faltar. "
                  if short else "") + "Veja em Inteligência → Datas fortes."
        specs.append(AlertSpec(f"data:{d.day.isoformat()}", AlertSeverity.WARNING if short else AlertSeverity.INFO,
                               f"{d.name} {when} ({d.day:%d/%m})", detail, "pagina"))
    return specs


def idle_alert(db: Session, rows, rules: dict) -> AlertSpec | None:
    """Um aviso só, com o total de dinheiro empatado em produtos parados (lista em Estoque e preços)."""
    from app.core.money import format_brl
    from app.services.idle import idle_products

    report = idle_products(db, rows, idle_days=int(rules.get("dias_sem_venda", 60)),
                           excess_days=int(rules.get("excesso_dias", 180)))
    if not report.items or not report.history_complete or report.tied_cents <= 0:
        return None
    return AlertSpec("parados", AlertSeverity.INFO,
                     f"{format_brl(report.tied_cents)} empatados em {plural(len(report.items), 'produto parado')}",
                     "Sem vender há muito tempo ou com estoque demais. Veja o que fazer em Estoque e preços → "
                     "Produtos parados.", "pagina")


DROP_SOURCE = "queda_vendas"
MAX_DROP_ALERTS = 5


def sales_drop_alerts(db: Session, rows) -> list[AlertSpec]:
    """Produto que vendia toda semana e parou (com estoque) e dia de vendas bem abaixo do normal."""
    from app.core.money import format_brl
    from app.services.sales_drop import BASE_WEEKS, QUIET_DAYS, stopped_products, weak_day

    specs = []
    stopped = stopped_products(db, available={r.product_id: r.available for r in rows})
    for s in stopped[:MAX_DROP_ALERTS]:
        last = f" Última venda em {s.last_sale:%d/%m}." if s.last_sale else ""
        specs.append(AlertSpec(f"parou:{s.product_id}", AlertSeverity.WARNING,
                               f"{s.name} parou de vender ({QUIET_DAYS} dias sem venda)",
                               f"Vendia cerca de {_num(s.weekly_avg)} por semana (vendeu em {s.weeks_selling} das "
                               f"últimas {BASE_WEEKS} semanas).{last} {s.hint}", "produto"))
    if len(stopped) > MAX_DROP_ALERTS:
        specs.append(AlertSpec("parou:resumo", AlertSeverity.INFO,
                               f"Mais {plural(len(stopped) - MAX_DROP_ALERTS, 'produto parou', 'produtos pararam')} de vender",
                               "Veja a lista em Estoque e preços → Pararam de vender.", "pagina"))
    weak = weak_day(db)
    if weak:
        specs.append(AlertSpec(f"dia_fraco:{weak.day.isoformat()}", AlertSeverity.WARNING,
                               f"Ontem ({weak.weekday}) vendeu {format_brl(weak.revenue_cents)}: "
                               f"{round((1 - weak.ratio) * 100)}% abaixo do normal",
                               f"Numa {weak.weekday} normal a loja vende cerca de {format_brl(weak.usual_cents)}. "
                               "Confira se algum anúncio forte pausou, perdeu o catálogo ou ficou sem estoque, "
                               "e se as contas estão conectadas.", "pagina"))
    return specs


def run_stock_watch(session_factory: sessionmaker[Session]):
    with session_factory() as db:
        if not has_real_data(db):
            return None

        def work(db: Session, agent) -> tuple[int, str]:
            rules = agent_rules(agent)
            rows = stock_rows(db, window_days=int(rules["janela_vendas_dias"]),
                              alert_days=rules["dias_alerta"], tolerance=int(rules["tolerancia_divergencia"]))
            specs, low, divergent = build_alerts(rows)
            idle_spec = idle_alert(db, rows, rules)
            if idle_spec:
                specs.append(idle_spec)
            sync_alerts(db, SLUG, specs)
            sync_alerts(db, CALENDAR_SOURCE, calendar_alerts(db))
            sync_alerts(db, DROP_SOURCE, sales_drop_alerts(db, rows))
            db.commit()
            parts = [f"{plural(low, 'produto')} com estoque baixo ou esgotado" if low else "Estoque em dia"]
            if divergent:
                parts.append(f"{plural(divergent, 'divergência')}")
            return len(rows), " · ".join(parts)

        return run_agent(db, SLUG, work)
