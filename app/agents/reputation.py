"""Termômetro da reputação — Mercado Livre e Shopee.

Shopee (30/11/2026): avisa quando um indicador da saúde da loja sai da meta da própria
Shopee (get_shop_performance) e quando a situação geral cai para "Precisa melhorar" ou "Ruim".

Compara as taxas de reclamações, atrasos e cancelamentos (lidas de /users/me)
com o limite do "verde" configurado e avisa ANTES de passar dele.

Os limites são configuráveis porque a documentação oficial traz tabelas
diferentes; os padrões seguem a tabela marcada como Brasil (MLB):
https://developers.mercadolivre.com.br/pt-br/reputacao-de-vendedores (consultado em 10/11/2026)
"""

from sqlalchemy.orm import Session, sessionmaker

from app.agents.base import run_agent
from app.agents.config import agent_rules, has_real_data
from app.core.alerts import AlertSpec, sync_alerts
from app.core.money import format_pct
from app.integrations.mercadolivre.auth import get_ml_account
from app.models.enums import AlertSeverity
from app.core.text import plural

SLUG = "reputacao"
METRICS = [("reclamacoes", "Reclamações", "limite_reclamacoes"),
           ("atrasos", "Atrasos no envio", "limite_atrasos"),
           ("cancelamentos", "Cancelamentos", "limite_cancelamentos")]


def build_alerts(metrics: dict, rules: dict) -> tuple[list[AlertSpec], list[str]]:
    specs, parts = [], []
    period = metrics.get("periodo")
    when = f" (últimos {period.replace('days', 'dias')})" if isinstance(period, str) else ""
    for key, label, rule_key in METRICS:
        rate = metrics.get(key)
        if rate is None:
            continue
        limit = rules[rule_key]
        parts.append(f"{label} {format_pct(rate, 2)}")
        if rate >= limit:
            specs.append(AlertSpec(key, AlertSeverity.CRITICAL,
                                   f"{label} no Mercado Livre em {format_pct(rate, 2)}: acima do limite do verde",
                                   f"Limite configurado: {format_pct(limit, 1)}{when}. A cor da reputação pode cair.",
                                   "reputacao"))
        elif rate >= limit * rules["aviso_pct"] / 100:
            specs.append(AlertSpec(key, AlertSeverity.WARNING,
                                   f"{label} no Mercado Livre em {format_pct(rate, 2)}: perto do limite do verde",
                                   f"Limite configurado: {format_pct(limit, 1)}{when}.", "reputacao"))
    return specs, parts


def shopee_alerts(extra: dict) -> list[AlertSpec]:
    """Indicadores da Shopee fora da meta + situação geral baixa."""
    from app.services.reputation import shopee_state

    specs = []
    for mid, metric in (extra.get("performance_metrics") or {}).items():
        if shopee_state(metric) == "ruim":
            specs.append(AlertSpec(f"shopee:{mid}", AlertSeverity.WARNING,
                                   f"{metric.get('nome')} na Shopee fora da meta",
                                   f"Atual {metric.get('atual')} · meta {metric.get('comparador')} {metric.get('meta')}. "
                                   "Veja em Reputação.", "reputacao"))
    level = extra.get("performance_level")
    if level in (1, 2):
        specs.append(AlertSpec("shopee:geral", AlertSeverity.CRITICAL if level == 1 else AlertSeverity.WARNING,
                               f"Saúde da loja na Shopee: {extra.get('performance_label')}",
                               "A Shopee pode reduzir a exposição dos anúncios. Veja os indicadores em Reputação.",
                               "reputacao"))
    return specs


def run_reputation_check(session_factory: sessionmaker[Session]):
    from app.integrations.shopee.auth import get_shopee_account

    with session_factory() as db:
        if not has_real_data(db):
            return None
        account, shopee = get_ml_account(db), get_shopee_account(db)
        if not (account and account.access_token_enc) and not (shopee and shopee.access_token_enc):
            return None

        def work(db: Session, agent) -> tuple[int, str]:
            ml = get_ml_account(db)
            metrics = ((ml.extra or {}) if ml else {}).get("reputation_metrics") or {}
            specs, parts = build_alerts(metrics, agent_rules(agent))
            sp = get_shopee_account(db)
            sp_specs = shopee_alerts((sp.extra or {}) if sp else {})
            specs += sp_specs
            if sp and (sp.extra or {}).get("performance_label"):
                parts.append(f"Shopee {sp.extra['performance_label']}"
                             + (f" ({plural(len(sp_specs), 'aviso')})" if sp_specs else ""))
            sync_alerts(db, SLUG, specs)
            db.commit()
            if not parts:
                return 0, "Aguardando os indicadores do Mercado Livre"
            return len(parts), " · ".join(parts)

        return run_agent(db, SLUG, work)
