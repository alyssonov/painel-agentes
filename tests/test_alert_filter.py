"""Filtro da faixa "O que pede atenção hoje" (por pessoa)."""

from app.models import Alert
from app.models.enums import AlertSeverity
from app.services import alert_filter
from tests.conftest import csrf_from


def _alerts(db):
    rows = [Alert(source="estoque", severity=AlertSeverity.WARNING, title="Pastilha esgotando"),
            Alert(source="margem", severity=AlertSeverity.WARNING, title="Venda no prejuízo"),
            Alert(source="ml", severity=AlertSeverity.CRITICAL, title="Mercado Livre desconectado")]
    db.add_all(rows)
    db.commit()
    return rows


def test_agrupa_por_tipo_e_esconde(db):
    rows = _alerts(db)
    result = alert_filter.apply(rows, {"estoque"})
    assert [a.title for a in result.alerts] == ["Venda no prejuízo", "Mercado Livre desconectado"]
    assert result.hidden_count == 1 and result.active
    counts = {c.key: c.count for c in result.choices}
    assert counts["estoque"] == 1 and counts["lucro"] == 1 and counts["contas"] == 1
    assert "outros" not in counts  # só aparece quando há aviso de origem desconhecida
    assert alert_filter.category_of(Alert(source="novo", title="x")) == "outros"


def test_escolha_fica_salva_por_pessoa(logged_client, db, user):
    _alerts(db)
    page = logged_client.get("/")
    assert "Pastilha esgotando" in page.text
    r = logged_client.post("/avisos/filtro", data={"csrf_token": csrf_from(page.text), "tipo": ["lucro", "contas"]},
                           follow_redirects=False)
    assert r.status_code == 303
    page = logged_client.get("/")
    assert "Pastilha esgotando" not in page.text and "Venda no prejuízo" in page.text
    assert 'class="filter-badge">' in page.text and "escondido" in page.text and "(s)" not in page.text
    assert alert_filter.hidden_for(db, user.id) >= {"estoque"}
    logged_client.post("/avisos/filtro", data={"csrf_token": csrf_from(page.text), "todos": "1"})
    assert "Pastilha esgotando" in logged_client.get("/").text


def test_ocultar_tudo(logged_client, db, user):
    """Ocultar tudo esconde todos os tipos; Mostrar tudo traz de volta."""
    _alerts(db)
    page = logged_client.get("/")
    assert "Ocultar tudo" in page.text and 'class="switch"' in page.text
    logged_client.post("/avisos/filtro", data={"csrf_token": csrf_from(page.text), "todos": "0"})
    html = logged_client.get("/").text
    assert "Pastilha esgotando" not in html and "Venda no prejuízo" not in html
    assert "Todos os avisos estão ocultos" in html and 'class="filter-badge">' in html
    logged_client.post("/avisos/filtro", data={"csrf_token": csrf_from(html), "todos": "1"})
    assert "Pastilha esgotando" in logged_client.get("/").text
