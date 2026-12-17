"""Busca por palavras em qualquer ordem (sem acento, sem maiúsculas), em todo o painel."""

from datetime import date, timedelta

from app.core.db import utcnow
from app.models import Listing, Order, OrderItem, Product
from app.models.enums import Channel, KanbanStatus
from app.models.product_extra import ProductExtra
from app.services.orders import OrderFilter, list_orders
from app.services.products import list_products
from app.services.search import matches, normalize, terms


def test_palavras_em_qualquer_ordem():
    title = "Protetor Escapamento Biz"
    assert matches(terms("protetor biz"), title)
    assert matches(terms("BIZ protetor"), title)
    assert matches(terms("escapamento"), title)
    assert not matches(terms("protetor cg"), title)  # todas as palavras precisam aparecer
    assert matches(terms("pecas"), "Moto Peças") and matches(terms("PEÇAS"), "moto pecas")
    assert matches(terms("cg160"), "Pastilha CG 160") and matches(terms("cg 160"), "Pastilha CG160")
    assert matches(terms("protetor de biz"), title)  # "de" é ignorado
    assert matches(terms("protetor"), "Biz", "SKU-PROTETOR")  # pode estar em campos diferentes
    assert normalize("  Retentor  Ø-30mm ") == "retentor 30mm" and terms("") == [] and matches([], "x")


def test_produtos(db):
    p = Product(sku="PROT-BIZ", name="Protetor Escapamento Biz", cost_cents=100)
    q = Product(sku="PAST-01", name="Pastilha de freio dianteira", cost_cents=100)
    db.add_all([p, q])
    db.flush()
    db.add(ProductExtra(product_id=q.id, compatibility=[{"marca": "Honda", "modelo": "Biz 125", "de": 2011, "ate": 2020}]))
    db.commit()
    assert [r.product.sku for r in list_products(db, q="protetor biz")] == ["PROT-BIZ"]
    assert {r.product.sku for r in list_products(db, q="biz")} == {"PROT-BIZ", "PAST-01"}  # Biz pela compatibilidade
    assert [r.product.sku for r in list_products(db, q="freio biz 125")] == ["PAST-01"]


def test_pedidos(db):
    o = Order(channel=Channel.ML, external_id="2000123", customer_short_name="Maria S.", items_total_cents=1,
              kanban_status=KanbanStatus.TO_PICK, ordered_at=utcnow() - timedelta(hours=1))
    o.items.append(OrderItem(sku="PROT-BIZ", title="Protetor Escapamento Biz", quantity=1, unit_price_cents=1))
    db.add(o)
    db.commit()
    assert [r.number for r in list_orders(db, OrderFilter(period="7", q="biz protetor")).rows] == ["2000123"]
    assert list_orders(db, OrderFilter(period="7", q="protetor cg")).rows == []


def test_tela_anuncios_busca_todos(logged_client, db):
    for i, title in enumerate(["Protetor Escapamento Biz 125", "Protetor de Carter CG", "Pastilha Biz"]):
        db.add(Listing(channel=Channel.ML, external_id=f"MLB{i}", item_id=f"MLB{i}", title=title, price_cents=4990,
                       status="active", synced_at=utcnow()))
    db.commit()
    html = logged_client.get("/anuncios?busca=protetor+biz").text
    assert "Protetor Escapamento Biz 125" in html and "Protetor de Carter CG" not in html and "Pastilha Biz" not in html
    assert "Nenhum anúncio tem todas essas palavras" in logged_client.get("/anuncios?busca=xyz+abc").text
    assert 'name="busca"' in logged_client.get("/anuncios").text


def test_busca_geral_do_topo(logged_client, db):
    """Caixa de busca no topo (17/12/2026): páginas, produtos, anúncios e pedidos numa tela só."""
    db.add(Product(sku="PROT-BIZ", name="Protetor Escapamento Biz", cost_cents=100))
    db.add(Listing(channel=Channel.ML, external_id="MLB9", item_id="MLB9", title="Protetor Biz 125",
                   price_cents=4990, status="active", synced_at=utcnow()))
    o = Order(channel=Channel.ML, external_id="2000999", customer_short_name="Ana P.", items_total_cents=1,
              kanban_status=KanbanStatus.TO_PICK, ordered_at=utcnow() - timedelta(hours=1))
    o.items.append(OrderItem(sku="PROT-BIZ", title="Protetor Escapamento Biz", quantity=1, unit_price_cents=1))
    db.add(o)
    db.commit()
    assert 'action="/busca"' in logged_client.get("/").text
    html = logged_client.get("/busca?q=biz+protetor").text
    assert "Protetor Escapamento Biz" in html and "Protetor Biz 125" in html and "2000999" in html
    assert 'value="biz protetor"' in html
    pages = logged_client.get("/busca?q=recebimento").text
    assert 'href="/margem/recebimentos"' in pages
    assert "Nada encontrado" in logged_client.get("/busca?q=xyzxyz").text


def test_sugestoes_enquanto_digita(logged_client, db):
    db.add(Product(sku="PROT-BIZ", name="Protetor Escapamento Biz", cost_cents=100))
    db.commit()
    assert logged_client.get("/busca/sugestoes?q=p").json() == {"items": []}
    data = logged_client.get("/busca/sugestoes?q=protetor").json()
    assert {"group": "Produtos", "label": "Protetor Escapamento Biz", "sub": "PROT-BIZ"}.items() <= data["items"][0].items()
    assert data["all"] == "/busca?q=protetor"
    pages = logged_client.get("/busca/sugestoes?q=despesa").json()["items"]
    assert pages and pages[0]["group"] == "Páginas" and pages[0]["href"] == "/financeiro/despesas"
    calc = logged_client.get("/busca/sugestoes?q=calculadora").json()["items"]
    assert calc[0]["href"] == "/precificacao/calculadora" and calc[0]["sub"] == "Operação › Precificação"


def test_busca_acha_abas_e_cadastros(logged_client, db):
    """"Pesquisar absolutamente tudo" (17/12/2026): abas, despesas, fornecedores, equipe…"""
    from app.models.expense import Expense
    from app.models.purchase import Supplier
    db.add(Expense(name="Aluguel do galpão", category="Estrutura", amount_cents=100000, start_month=date(2026, 1, 1)))
    db.add(Supplier(name="Distribuidora Moto Sul"))
    db.commit()
    html = logged_client.get("/busca?q=calculadora").text
    assert 'href="/precificacao/calculadora"' in html and "Nada encontrado" not in html
    assert "Aluguel do galpão" in logged_client.get("/busca?q=galpao").text
    assert "Distribuidora Moto Sul" in logged_client.get("/busca?q=moto+sul").text
    assert 'placeholder="Buscar"' in html


def test_toda_pagina_do_painel_esta_na_busca():
    """Página nova (GET sem parâmetro) precisa entrar em PAGES de app/services/search_index.py."""
    import re
    from pathlib import Path
    from app.services.search_index import PAGES
    fora = {"/busca", "/busca/sugestoes", "/login", "/parciais/agentes", "/parciais/pedidos", "/tv/parcial",
            "/envios/conferir/pedido", "/margem/venda", "/relatorios/previa", "/precificacao/correcao/lista-ml"}
    known = {href for href, *_ in PAGES}
    missing = []
    for f in Path("app/web/routes").glob("*.py"):
        text = f.read_text(encoding="utf-8")
        m = re.search(r'APIRouter\(prefix="([^"]*)"', text)
        prefix = m.group(1) if m else ""
        for path in re.findall(r'@router\.get\("([^"]*)"', text):
            full = (prefix + path) or "/"
            if "{" in full or re.search(r"\.(csv|xlsx|pdf|json|png|ics)$", full) or "/conectar" in full \
                    or "/retorno" in full or full in fora:
                continue
            if full not in known:
                missing.append(full)
    assert missing == []
