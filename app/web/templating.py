"""Configuração dos templates Jinja2 e dados comuns a todas as páginas."""

import time
from app.core.themes import THEMES, theme_of
from pathlib import Path
from typing import Any

from fastapi import Request
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.config import get_settings
from app.core.permissions import required_permission
from app.core.money import format_brl, format_pct
from app.core.security import get_or_create_csrf_token
from app.core.timeutil import time_ago, to_local
from app.services.dashboard import integrations

TEMPLATES_DIR = Path(__file__).parent / "templates"
templates = Jinja2Templates(directory=TEMPLATES_DIR)
templates.env.filters["brl"] = format_brl
# Reais arredondados, sem centavos (ex.: "R$ 184.328") — quadro da Meta do mês (pedido do dono, 18/12/2026).
templates.env.filters["brl_round"] = lambda cents: format_brl(round((cents or 0) / 100) * 100)[:-3]
# Versão dos arquivos de estilo/JS (o "?v=" dos links): é a data da última mudança em
# static/css e static/js. Assim o navegador pega o CSS/JS novo assim que o arquivo muda,
# mesmo que o painel não tenha sido reiniciado (ex.: só o CSS mudou no git pull).
_STATIC_DIR = Path(__file__).parent / "static"


class _AssetVersion:
    """Vira texto na hora de montar a página (lê só a data dos arquivos)."""

    def __str__(self) -> str:
        files = [*_STATIC_DIR.glob("css/*.css"), *_STATIC_DIR.glob("js/*.js")]
        try:
            return str(int(max(f.stat().st_mtime for f in files)))
        except (OSError, ValueError):
            return str(int(time.time()))


templates.env.globals["asset_v"] = _AssetVersion()
templates.env.filters["pct"] = format_pct
# Singular ou plural pela quantidade: {{ n|plural("pedido") }} → "1 pedido" / "3 pedidos".
from app.core.text import plural as _plural, plural_words as _plural_words  # noqa: E402
templates.env.filters["plural"] = _plural
templates.env.filters["plural_words"] = _plural_words
# Data (UTC no banco) → dia no fuso da loja, ex.: 03/11/2026
templates.env.filters["localdate"] = lambda dt: to_local(dt).strftime("%d/%m/%Y") if dt else ""
templates.env.filters["ago"] = time_ago  # "há 3 h" (a data completa vai no title)
templates.env.filters["localtime"] = lambda dt: to_local(dt).strftime("%H:%M") if dt else ""


def reputation_tone(label: str | None) -> str:
    """Cor do card de reputação: verde (boa), âmbar (amarela), vermelho (laranja/vermelha)."""
    text = (label or "").lower()
    if not text or "sem reputação" in text:
        return "info"
    if "vermelha" in text or "laranja" in text:
        return "bad"
    if "amarela" in text:
        return "warn"
    return "ok"


def overall_reputation_tone(ml_label: str | None, shopee_level: int | None) -> str:
    """Cor do card com as duas lojas: vale a pior situação (Shopee: 1 Ruim … 4 Excelente)."""
    order = ["bad", "warn", "ok", "info"]
    tones = [reputation_tone(ml_label)] if ml_label else []
    if shopee_level:
        tones.append({1: "bad", 2: "warn"}.get(shopee_level, "ok"))
    return min(tones, key=order.index) if tones else "info"


templates.env.filters["rep_tone"] = reputation_tone
templates.env.globals["overall_reputation_tone"] = overall_reputation_tone

# Menu lateral agrupado por área: (título do grupo ou None, [(endereço, nome, ícone), ...]).
# Só entram páginas que existem de verdade (nada de telas vazias "em breve").
NAV_GROUPS = [
    (None, [("/", "Visão geral", "home")]),
    ("Operação", [("/pedidos", "Pedidos", "cart"), ("/produtos", "Produtos", "box"),
                  ("/anuncios", "Anúncios", "tag"), ("/estoque-precos", "Estoque", "layers"),
                  ("/compras", "Compras", "clipboard"), ("/tarefas", "Tarefas", "check"),
                  ("/precificacao", "Precificação", "calc")]),
    ("Atendimento", [("/perguntas", "Perguntas", "chat"), ("/pos-venda", "Pós-venda", "truck"),
                     ("/devolucoes", "Devoluções", "return"), ("/reputacao", "Reputação", "star")]),
    ("Financeiro", [("/margem", "Lucro real", "coins"), ("/margem/recebimentos", "Recebimentos", "wallet"),
                    ("/financeiro/dre", "DRE do mês", "file"), ("/financeiro/caixa", "Caixa previsto", "wallet"), ("/financeiro/despesas", "Despesas", "receipt"),
                    ("/publicidade", "Publicidade", "trend"), ("/margem/graficos", "Gráficos", "chart"),
                    ("/margem/curva-abc", "Curva ABC", "star")]),
    ("Inteligência", [("/assistente", "Assistente", "chat"), ("/agentes", "Agentes", "bot"),
                      ("/automacoes", "Automações", "mail"), ("/relatorios", "Relatórios", "file"),
                      ("/calendario", "Datas fortes", "calendar")]),
    ("Administração", [("/equipe", "Equipe", "users"), ("/historico", "Histórico", "receipt"),
                       ("/integracoes", "Contas conectadas", "plug")]),
]
NAV_ITEMS = [item for _title, items in NAV_GROUPS for item in items]


def home_pages_for(perms) -> list[tuple[str, str]]:
    """Páginas do menu que a pessoa pode abrir, para escolher onde o painel abre depois do login."""
    from app.core.permissions import required_permission

    return [(path, label) for path, label, _icon in NAV_ITEMS if required_permission("GET", path) in perms]


def home_for(user) -> str:
    """Onde o painel abre depois do login: a página escolhida em Equipe, se ainda puder abrir; senão, Visão geral."""
    path = getattr(user, "home_path", None)
    if path and path in dict(home_pages_for(user.effective_permissions)):
        return path
    return "/"
# Sugestões que aparecem no chat flutuante do Assistente.
ASSISTANT_SUGGESTIONS = ["Quanto vendi hoje?", "O que está esperando por mim?", "Onde vejo o lucro de uma venda?"]


def active_nav(path: str) -> str:
    """Item do menu da página atual: o endereço mais específico que combina (ex.: /margem/venda → Lucro real)."""
    best = "/"
    for href, _label, _icon in NAV_ITEMS:
        if href != "/" and (path == href or path.startswith(href + "/")) and len(href) > len(best):
            best = href
    return best if (best != "/" or path == "/") else ""


def nav_icon(href: str) -> str:
    """Ícone do item do menu (usado ao lado do título da página)."""
    for item_href, _label, icon in NAV_ITEMS:
        if item_href == href:
            return icon
    return ""


def nav_for(user) -> list:
    """Menu só com o que a pessoa pode abrir (mesmas regras do servidor)."""
    if user is None:
        return NAV_GROUPS
    groups = []
    for title, items in NAV_GROUPS:
        allowed = [item for item in items if user.can(required_permission("GET", item[0]))]
        if allowed:
            groups.append((title, allowed))
    return groups


def flash(request: Request, message: str, kind: str = "ok") -> None:
    """Guarda uma mensagem para mostrar na próxima página (ex.: "Olist conectado!")."""
    request.session["flash"] = {"message": message, "kind": kind}


def _store_name(user) -> str | None:
    if user is None:
        return None
    from sqlalchemy.orm import object_session

    from app.models.company import Company
    session = object_session(user)
    company = session.get(Company, user.company_id) if session is not None else None
    return company.name if company else None


def render(request: Request, template: str, context: dict[str, Any] | None = None,
           *, db: Session | None = None, status_code: int = 200):
    """Renderiza uma página, incluindo os dados que toda página precisa."""
    accounts = integrations(db) if db is not None else []
    base = {
        "dry_run": get_settings().dry_run,
        # Há alguma conta real conectada? Muda o texto da faixa do modo simulação.
        "real_data": any(a.is_real for a in accounts),
        "csrf_token": get_or_create_csrf_token(request.session),
        "nav_items": NAV_ITEMS,
        "nav_groups": nav_for(getattr(request.state, "user", None)),
        "active_nav": active_nav(request.url.path),
        "page_icon": nav_icon(active_nav(request.url.path)),
        "current_path": request.url.path,
        "user": getattr(request.state, "user", None),
        # Nome da loja de quem está logado (etiqueta no topo de todas as telas).
        "store_name": _store_name(getattr(request.state, "user", None)),
        # can("ver_financeiro") nos templates: esconde o que a pessoa não pode ver.
        "can": lambda perm: bool(getattr(request.state, "user", None)) and request.state.user.can(perm),
        "integrations": accounts,
        "flash": request.session.pop("flash", None),
        "assistant_suggestions": ASSISTANT_SUGGESTIONS,
        # Tema de cores de quem está logado (escolha por pessoa, 17/12/2026).
        "theme": theme_of(getattr(request.state, "user", None)),
        "themes": THEMES,
    }
    base.update(context or {})
    return templates.TemplateResponse(request, template, base, status_code=status_code)
