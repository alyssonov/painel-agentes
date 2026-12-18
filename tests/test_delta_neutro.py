"""Variação que arredonda para 0% fica neutra (cinza, seta reta) — pedido do dono, 14/12/2026."""
from app.web.templating import templates


def render(src: str, **ctx) -> str:
    return templates.env.from_string('{% from "_delta.html" import tone, delta_pill %}' + src).render(**ctx).strip()


def test_zero_fica_neutro():
    assert render("{{ tone(0) }}") == "tone-flat"
    assert render("{{ tone(0.04) }}") == "tone-flat"  # arredonda para 0,0%
    assert render("{{ tone(0.3) }}") == "tone-ok"  # 0,3%: com 1 casa já aparece (pedido do dono, 18/12/2026)
    assert "0,3%" in render("{{ delta_pill(0.3) }}")
    html = render("{{ delta_pill(0) }}")
    assert 'class="delta flat"' in html and "→" in html


def test_sobe_desce_e_sem_base():
    assert render("{{ tone(none) }}") == "tone-info"
    assert render("{{ tone(4) }}") == "tone-ok"
    assert render("{{ tone(-4) }}") == "tone-bad"
    assert "↗" in render("{{ delta_pill(4) }}")
    assert "↘" in render("{{ delta_pill(-4) }}")
    assert render("{{ delta_pill(none) }}") == ""


def test_margem_com_uma_casa():
    assert render("{{ tone(0.04, 1) }}") == "tone-flat"
    assert render("{{ tone(0.3, 1) }}") == "tone-ok"
