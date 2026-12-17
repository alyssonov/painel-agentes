"""Temas de cores do painel, escolhidos por pessoa (pedido do dono, 17/12/2026).

O padrão é o Azul-noite (as cores de `:root` em app.css). Cada outro tema só troca as
variáveis de cor em `html[data-theme="<chave>"]` no app.css, e tem a sua versão do
símbolo (`static/img/robo-<chave>.svg`). As cores de aviso (verde, âmbar, vermelho)
continuam com o mesmo significado em todos.
"""

DEFAULT_THEME = "azul"

# chave: nome que aparece na escolha. As cores ficam no app.css (html[data-theme] e .theme-sw-<chave>).
THEMES: dict[str, str] = {
    "azul": "Azul-noite",
    "roxo": "Roxo profundo",
    "petroleo": "Petróleo e ciano",
    "preto": "Preto e branco",
    "oceano": "Oceano",
    "claro": "Claro azul",
}


def theme_of(user) -> str:
    """Tema de quem está logado (o padrão se não escolheu ou se o tema saiu da lista)."""
    theme = getattr(user, "theme", None)
    return theme if theme in THEMES else DEFAULT_THEME
