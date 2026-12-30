"""Temas de cores do painel, escolhidos por pessoa (pedido do dono, 17/12/2026).

O padrão é o Azul (as cores de `:root` em app.css). Cada outro tema só troca as
variáveis de cor em `html[data-theme="<chave>"]` no app.css, e tem a sua versão do
símbolo (`static/img/robo-<chave>.svg`). As cores de aviso (verde, âmbar, vermelho)
continuam com o mesmo significado em todos.
"""

DEFAULT_THEME = "azul"

# chave: nome que aparece na escolha. As cores ficam no app.css (html[data-theme] e .mini-<chave>).
THEMES: dict[str, str] = {  # ordem da escolha, 2 por linha (pedido do dono, 18/12/2026)
    "azul": "Azul",
    "claro": "Branco",
    "petroleo": "Verde",
    "cinza": "Cinza",
    "roxo": "Roxo",
    "preto": "Preto",
    "noite": "Noite",  # preto azulado + azul elétrico (variação 45, pedido do dono em 30/12/2026)
}


def theme_of(user) -> str:
    """Tema de quem está logado (o padrão se não escolheu ou se o tema saiu da lista)."""
    theme = getattr(user, "theme", None)
    return theme if theme in THEMES else DEFAULT_THEME
