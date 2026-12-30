"""Dinheiro: guardado em centavos (inteiro), exibido no formato brasileiro."""


def format_brl(cents: int, *, with_symbol: bool = True) -> str:
    """Formata centavos como reais. Ex.: 123456 -> 'R$ 1.234,56'."""
    sign = "-" if cents < 0 else ""
    reais, centavos = divmod(abs(int(cents)), 100)
    inteiro = f"{reais:,}".replace(",", ".")
    texto = f"{sign}{inteiro},{centavos:02d}"
    return f"R$ {texto}" if with_symbol else texto


def format_pct(value: float | None, digits: int = 1) -> str:
    """Formata porcentagem no padrão brasileiro. Ex.: 18.25 -> '18,3%'; 18.0 -> '18%'.

    Sem a vírgula quando a casa decimal é zero (pedido do dono em 30/12/2026).
    """
    if value is None:
        return "—"
    text = f"{value:.{digits}f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    if text in ("-0", ""):
        text = "0"
    return f"{text}%".replace(".", ",")
