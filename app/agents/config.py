"""Regras configuráveis de cada agente (editáveis na página Agentes)."""

from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Agent, IntegrationAccount


@dataclass(frozen=True)
class Rule:
    key: str
    label: str
    default: float
    minimum: float
    maximum: float
    suffix: str = ""


RULES: dict[str, list[Rule]] = {
    "estoque": [
        Rule("dias_alerta", "Avisar quando o estoque durar menos de", 7, 1, 60, "dias"),
        Rule("janela_vendas_dias", "Calcular a média de vendas dos últimos", 30, 7, 90, "dias"),
        Rule("tolerancia_divergencia", "Diferença aceita entre Olist e anúncio", 0, 0, 50, "unidades"),
        Rule("prazo_fornecedor_dias", "Sugestão de compra: o fornecedor leva para entregar", 10, 1, 90, "dias"),
        Rule("cobertura_dias", "Sugestão de compra: comprar o suficiente para vender por", 30, 7, 180, "dias"),
        Rule("dias_sem_venda", "Produto parado: sem vender há mais de", 60, 15, 365, "dias"),
        Rule("excesso_dias", "Estoque demais: quando dura mais de", 180, 60, 720, "dias"),
    ],
    "nfe": [
        Rule("horas_sem_nota", "Avisar pedido parado sem nota há mais de", 24, 1, 120, "horas"),
    ],
    "despacho": [
        Rule("horas_aviso", "Avisar quando faltar menos de", 24, 1, 72, "horas para o prazo"),
    ],
    "reputacao": [
        Rule("limite_reclamacoes", "Limite do verde para reclamações", 2, 0.1, 20, "%"),
        Rule("limite_atrasos", "Limite do verde para atrasos no envio", 10, 0.5, 40, "%"),
        Rule("limite_cancelamentos", "Limite do verde para cancelamentos", 1.5, 0.1, 20, "%"),
        Rule("aviso_pct", "Avisar ao chegar a esta parte do limite", 80, 30, 100, "% do limite"),
    ],
    "precos": [
        Rule("margem_minima_pct", "Nunca sugerir preço com lucro real abaixo de", 15, 0, 80, "%"),
        Rule("variacao_maxima_pct", "No automático, mudar no máximo", 10, 1, 50, "% do preço por vez"),
    ],
    "impulsionar": [
        Rule("produtos_por_vez", "Impulsionar até", 5, 1, 5, "anúncios a cada 4 horas"),
        Rule("dias_vendas", "Escolher pelos que mais venderam nos últimos", 30, 7, 90, "dias"),
        Rule("estoque_minimo", "Só anúncios com pelo menos", 1, 1, 100, "unidades em estoque"),
    ],
    "anuncios": [
        Rule("nota_minima_qualidade", "Sugerir melhorias para anúncios com nota de qualidade abaixo de", 70, 10, 100,
             "(de 0 a 100)"),
        Rule("sugestoes_por_semana", "Máximo de sugestões por semana", 10, 1, 50, "anúncios"),
    ],
    "avaliacoes": [
        Rule("limite_reclamacoes_pct", "Avisar produto com reclamações acima de", 5, 0.5, 50, "% das vendas (90 dias)"),
        Rule("nota_minima", "Avisar produto com nota abaixo de", 4.0, 1, 5, "estrelas"),
    ],
    "posvenda": [
        Rule("horas_urgente", "Reclamação vira urgente quando faltar menos de", 24, 1, 72, "horas para responder"),
        Rule("conversas_por_rodada", "Sugerir respostas para no máximo", 15, 1, 50, "conversas por rodada"),
        Rule("dias_conversas", "Considerar conversas dos últimos", 30, 3, 60, "dias"),
    ],
    "relatorio": [
        Rule("hora_envio", "Enviar o relatório diário a partir das", 19, 0, 23, "horas"),
    ],
    "margem": [
        Rule("janela_dias", "Analisar as vendas dos últimos", 7, 1, 60, "dias"),
        Rule("margem_minima_pct", "Avisar produtos com margem abaixo de", 5, -50, 80, "%"),
    ],
}


def agent_rules(agent: Agent) -> dict[str, float]:
    """Regras do agente, com os valores padrão para o que não foi configurado."""
    saved = agent.config or {}
    return {rule.key: float(saved.get(rule.key, rule.default)) for rule in RULES.get(agent.slug, [])}


def has_real_data(db: Session) -> bool:
    """Há alguma conta real conectada? Sem isso (simulação), os agentes não mexem nos alertas."""
    return bool(db.scalar(select(func.count()).select_from(IntegrationAccount).where(
        IntegrationAccount.is_demo.is_(False), IntegrationAccount.access_token_enc.is_not(None))))
