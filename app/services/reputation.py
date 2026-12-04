"""Reputação das duas lojas: indicadores do Mercado Livre (limites do agente) e da Shopee (metas da Shopee).

Só leitura. Os números vêm das sincronizações (ML: /users/me; Shopee: get_shop_performance).
"""

from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.agents.config import agent_rules
from app.core.money import format_pct
from app.integrations.mercadolivre.auth import get_ml_account
from app.integrations.shopee.auth import get_shopee_account
from app.models.enums import Provider

ML_METRICS = [("reclamacoes", "Reclamações", "limite_reclamacoes"),
              ("atrasos", "Atrasos no envio", "limite_atrasos"),
              ("cancelamentos", "Cancelamentos", "limite_cancelamentos")]
UNITS = {1: "", 2: "%", 3: " s", 4: " dias", 5: " h"}  # "dias" vira "dia" quando o valor é 1 (_fmt)


@dataclass
class Indicator:
    name: str
    value: str
    target: str
    state: str  # ok | atencao | ruim | sem_dado


def _fmt(value: float | None, unit: int | None) -> str:
    if value is None:
        return "—"
    text = f"{value:.2f}".rstrip("0").rstrip(".").replace(".", ",")
    suffix = UNITS.get(unit or 1, "")
    return text + (" dia" if suffix == " dias" and value == 1 else suffix)


def shopee_state(metric: dict) -> str:
    """Bate a meta da Shopee? (comparador: <, <=, >, >=, =)."""
    value, target, comp = metric.get("atual"), metric.get("meta"), metric.get("comparador")
    if value is None or target is None or not comp:
        return "sem_dado"
    ok = {"<": value < target, "<=": value <= target, ">": value > target, ">=": value >= target,
          "=": value == target}.get(comp)
    return "sem_dado" if ok is None else ("ok" if ok else "ruim")


def shopee_indicators(extra: dict) -> list[Indicator]:
    out = []
    for metric in (extra.get("performance_metrics") or {}).values():
        target = f"{metric.get('comparador') or ''} {_fmt(metric.get('meta'), metric.get('unidade'))}".strip()
        out.append(Indicator(metric.get("nome") or "Indicador", _fmt(metric.get("atual"), metric.get("unidade")),
                             target, shopee_state(metric)))
    return out


def ml_indicators(metrics: dict, rules: dict) -> list[Indicator]:
    out = []
    for key, label, rule_key in ML_METRICS:
        rate, limit = metrics.get(key), rules[rule_key]
        if rate is None:
            out.append(Indicator(label, "—", f"< {format_pct(limit, 1)}", "sem_dado"))
            continue
        state = "ruim" if rate >= limit else ("atencao" if rate >= limit * rules["aviso_pct"] / 100 else "ok")
        out.append(Indicator(label, format_pct(rate, 2), f"< {format_pct(limit, 1)}", state))
    return out


def _demo_account(db: Session, provider: str):
    from sqlalchemy import select

    from app.models import IntegrationAccount
    return db.scalar(select(IntegrationAccount).where(IntegrationAccount.provider == provider,
                                                      IntegrationAccount.is_demo.is_(True)))


def reputation_view(db: Session) -> dict:
    from sqlalchemy import select

    from app.models import Agent

    agent = db.scalar(select(Agent).where(Agent.slug == "reputacao"))
    rules = agent_rules(agent) if agent else {"limite_reclamacoes": 2, "limite_atrasos": 10,
                                               "limite_cancelamentos": 1.5, "aviso_pct": 80}
    ml, shopee = get_ml_account(db), get_shopee_account(db)
    # Sem conta real: a loja fictícia da simulação (a Visão geral também mostra a dela).
    ml_demo = None if ml else _demo_account(db, Provider.ML)
    shopee_demo = None if shopee else _demo_account(db, Provider.SHOPEE)
    ml, shopee = ml or ml_demo, shopee or shopee_demo
    ml_extra, sp_extra = (ml.extra or {}) if ml else {}, (shopee.extra or {}) if shopee else {}
    return {
        "ml_connected": bool(ml and (ml.access_token_enc or ml.is_demo)),
        "ml_label": ml_extra.get("reputation_label"),
        "ml_period": (ml_extra.get("reputation_metrics") or {}).get("periodo"),
        "ml": ml_indicators(ml_extra.get("reputation_metrics") or {}, rules),
        "shopee_connected": bool(shopee and (shopee.access_token_enc or shopee.is_demo)),
        "demo": bool(ml_demo or shopee_demo),
        "shopee_rating": sp_extra.get("rating"),
        "shopee_label": sp_extra.get("performance_label"),
        "shopee_level": sp_extra.get("performance_level"),
        "shopee_error": sp_extra.get("performance_error"),
        "shopee": shopee_indicators(sp_extra),
    }
