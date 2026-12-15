"""Filtro da faixa "O que pede atenção hoje": cada pessoa escolhe os tipos de aviso que quer ver.

Os avisos vêm de várias origens (``alerts.source``: agente, sincronização ou conta). Aqui elas
são agrupadas em tipos com nome simples. A escolha fica guardada por pessoa nas regras da loja
(``store_settings``, chave ``avisos_ocultos:<id da pessoa>``), então vale em qualquer computador.
Esconder só muda o que aparece na Visão geral: o aviso continua aberto e as automações seguem
avisando por e-mail normalmente.
"""

from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.models import Alert
from app.services.store_settings import get_setting, set_setting

# Tipo → (nome no painel, origens que entram nele). A ordem é a dos botões.
CATEGORIES: dict[str, tuple[str, tuple[str, ...]]] = {
    "envios": ("Envios", ("despacho",)),
    "estoque": ("Estoque", ("estoque", "full", "full_shopee")),
    "datas": ("Datas fortes de venda", ("calendario",)),
    "lucro": ("Lucro, preços e custos", ("margem", "margem_caiu", "preco_custo", "precos", "onix")),
    "atendimento": ("Perguntas e pós-venda", ("perguntas", "perguntas_espera", "posvenda", "devolucoes", "avaliacoes")),
    "reputacao": ("Reputação", ("reputacao",)),
    "anuncios": ("Anúncios", ("anuncios", "compatibilidade")),
    "publicidade": ("Publicidade", ("publicidade",)),
    "nfe": ("Notas fiscais", ("nfe",)),
    "contas": ("Contas conectadas", ("ml", "shopee", "olist", "relatorio")),
}
OTHER = "outros"
OTHER_LABEL = "Outros"
_BY_SOURCE = {source: key for key, (_label, sources) in CATEGORIES.items() for source in sources}


def category_of(alert: Alert) -> str:
    return _BY_SOURCE.get(alert.source, OTHER)


def _key(user_id: int) -> str:
    return f"avisos_ocultos:{user_id}"


def hidden_for(db: Session, user_id: int) -> set[str]:
    value = get_setting(db, _key(user_id)) or []
    return {str(v) for v in value} if isinstance(value, list) else set()


def save_hidden(db: Session, user_id: int, shown: list[str]) -> set[str]:
    """Guarda o que a pessoa NÃO quer ver (o complemento do que marcou). Devolve os ocultos."""
    valid = list(CATEGORIES) + [OTHER]
    hidden = [k for k in valid if k not in set(shown)]
    set_setting(db, _key(user_id), hidden)
    return set(hidden)


@dataclass
class Choice:
    key: str
    label: str
    count: int
    shown: bool


@dataclass
class Filtered:
    alerts: list[Alert]
    choices: list[Choice]
    hidden_count: int

    @property
    def active(self) -> bool:
        return any(not c.shown for c in self.choices)


@dataclass
class AlertGroup:
    """Avisos de um tipo, para a lista detalhada em Tarefas."""

    key: str
    label: str
    alerts: list[Alert]


def grouped(alerts: list[Alert]) -> list[AlertGroup]:
    """Avisos separados por tipo (na ordem do filtro), mantendo a ordem de urgência dentro de cada um."""
    labels = [(k, label) for k, (label, _s) in CATEGORIES.items()] + [(OTHER, OTHER_LABEL)]
    by_key: dict[str, list[Alert]] = {}
    for alert in alerts:
        by_key.setdefault(category_of(alert), []).append(alert)
    return [AlertGroup(k, label, by_key[k]) for k, label in labels if by_key.get(k)]


def apply(alerts: list[Alert], hidden: set[str]) -> Filtered:
    """Separa os avisos que aparecem e monta as opções do filtro (com quantos há de cada tipo)."""
    counts: dict[str, int] = {}
    for alert in alerts:
        counts[category_of(alert)] = counts.get(category_of(alert), 0) + 1
    labels = [(k, label) for k, (label, _s) in CATEGORIES.items()] + [(OTHER, OTHER_LABEL)]
    choices = [Choice(k, label, counts.get(k, 0), k not in hidden) for k, label in labels
               if counts.get(k) or k != OTHER]
    shown = [a for a in alerts if category_of(a) not in hidden]
    return Filtered(shown, choices, len(alerts) - len(shown))
