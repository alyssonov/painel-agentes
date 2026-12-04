"""Singular ou plural pela quantidade (sem "pedido(s)")."""

from app.core.text import fix_marks, plural, plural_words


def test_plural_regular_e_irregular():
    assert plural(1, "pedido") == "1 pedido"
    assert plural(3, "pedido") == "3 pedidos"
    assert plural(0, "venda") == "0 vendas"
    assert plural(2, "reclamação") == "2 reclamações"
    assert plural(2, "item") == "2 itens"
    assert plural(2, "produto vendido") == "2 produtos vendidos"
    assert plural(1, "SKU não encontrado", "SKUs não encontrados") == "1 SKU não encontrado"
    assert plural_words(5, "pôde", "puderam") == "puderam"


def test_fix_marks():
    assert fix_marks("pedido(s) atrasado(s)", 1) == "pedido atrasado"
    assert fix_marks("reclamação(ões) aberta(s)", 2) == "reclamações abertas"


def test_paginas_sem_marca_de_plural(logged_client):
    for path in ("/", "/pedidos", "/produtos", "/estoque", "/lucro", "/curva-abc", "/estados"):
        html = logged_client.get(path).text
        assert "(s)" not in html and "(ões)" not in html, path
