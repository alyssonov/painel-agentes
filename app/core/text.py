"""Textos do painel: singular ou plural conforme a quantidade ("1 pedido", "3 pedidos").

Use sempre `plural` em vez de escrever "pedido(s)" (decisão do dono em 04/12/2026).
"""

import re

# Marcas antigas de plural: "pedido(s)", "reclamação(ões)", "item(ns)", "mês(es)".
_MARK = re.compile(r"(\w+)\((s|es|ns|ões)\)")


def _plural_word(word: str) -> str:
    """Plural regular de uma palavra em português (os casos que aparecem no painel)."""
    if word.endswith("ão"):
        return word[:-2] + "ões"
    if word.endswith("m"):
        return word[:-1] + "ns"
    if word.endswith(("r", "z", "s")):
        return word + "es"
    if word.endswith("l"):
        return word[:-1] + "is"
    return word + "s"


def plural_words(n, singular: str, plural: str | None = None) -> str:
    """Só as palavras, no singular (n = 1, ou -1) ou no plural (o resto, inclusive 0).

    Sem `plural`, cada palavra de `singular` vai para o plural regular
    ("produto vendido" → "produtos vendidos")."""
    try:
        one = abs(int(n)) == 1
    except (TypeError, ValueError):
        one = False
    if one:
        return singular
    return plural if plural is not None else " ".join(_plural_word(w) for w in singular.split(" "))


def plural(n, singular: str, plural: str | None = None) -> str:
    """O número e as palavras na forma certa: plural(1, "pedido") → "1 pedido"; plural(3, "pedido") → "3 pedidos"."""
    return f"{n} {plural_words(n, singular, plural)}"


def fix_marks(text: str, n) -> str:
    """Troca marcas antigas ("pedido(s)") pela forma certa para `n` (para textos já guardados)."""
    def repl(m: re.Match) -> str:
        word, mark = m.group(1), m.group(2)
        return plural_words(n, word, {"s": word + "s", "es": word + "es", "ns": word[:-1] + "ns",
                                      "ões": word[:-2] + "ões"}[mark])
    return _MARK.sub(repl, text)
