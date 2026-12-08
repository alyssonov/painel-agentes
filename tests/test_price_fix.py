"""Correção de preço: margem, preço ideal, plano semanal (3%/semana) e caixinha."""

from datetime import timedelta

from sqlalchemy import select

from app.core.db import utcnow
from app.core.timeutil import local_today
from app.models import Listing, Order, OrderItem, PriceFix, Product
from app.models.enums import Channel
from app.services import price_fix as pf
from tests.conftest import csrf_from


def test_plano_sobe_no_maximo_3_por_cento_por_semana():
    steps = pf.weekly_steps(10000, 11990, sold=5, ending_90=False)
    assert steps[-1] == 11990 and len(steps) == 7
    prev = 10000
    for price in steps:
        assert price <= round(prev * 1.03) + 1  # nunca mais de 3% sobre o preço anterior
        prev = price
    assert pf.weekly_steps(10000, 11990, sold=0) == [11990]  # sem vendas: direto ao ideal
    assert pf.weekly_steps(12000, 11990, sold=3) == []         # já está acima
    with_90 = pf.weekly_steps(10000, 13990, sold=5, ending_90=True)
    assert sum(p % 100 == 90 for p in with_90) >= len(with_90) - 2  # quase todos terminam em ,90
    prev = 10000
    for price in with_90:
        assert prev * 1.015 <= price <= prev * 1.03 + 1 or price == 13990  # anda pelo menos metade dos 3%
        prev = price
    assert pf.weekly_steps(4445, 10790, sold=5)[0] >= 4445 * 1.015


def _setup(db, *, price=5000, sold=2):
    p = Product(sku="CAPA", name="Capa de Chuva", cost_cents=3000)
    db.add(p)
    db.flush()
    listing = Listing(channel=Channel.SHOPEE, external_id="111-1", item_id="111", title="Capa de Chuva Moto",
                      price_cents=price, status="active", product_id=p.id, synced_at=utcnow())
    db.add(listing)
    for i in range(sold):
        o = Order(channel=Channel.SHOPEE, external_id=f"S{i}", customer_short_name="A.", items_total_cents=price,
                  ordered_at=utcnow() - timedelta(days=3))
        o.items.append(OrderItem(sku="CAPA", title="Capa", quantity=1, unit_price_cents=price, product_id=p.id))
        db.add(o)
    db.commit()
    return listing


def test_margem_ideal_e_plano(db):
    listing = _setup(db)
    rows = pf.build(db, target_pct=20, ending_90=True)
    r = rows[0]
    assert r.below and r.margin_pct < 20 and r.ideal_cents > r.current_cents and r.ideal_cents % 100 == 90
    assert r.sold_units == 2 and r.this_week is not None and r.steps[-1].price_cents == r.ideal_cents
    assert r.steps[0].price_cents <= round(5000 * 1.03) + 1
    assert pf.filter_and_sort(rows, show="acima") == []
    assert pf.filter_and_sort(rows, show="esta_semana")[0].listing.id == listing.id


def test_dois_ajustes_na_mesma_semana_e_historico(db, user):
    listing = _setup(db, price=4445)  # plano longo
    r = pf.build(db, target_pct=20, ending_90=True)[0]
    first, second = r.steps[0].price_cents, r.steps[1].price_cents
    total = r.weeks
    assert r.hidden_steps == max(0, total - pf.SHOW_STEPS)
    pf.mark_done(db, listing, first, user.id)
    pf.mark_done(db, listing, second, user.id)  # segundo ajuste na mesma semana: pode
    db.commit()
    r = pf.build(db, target_pct=20, ending_90=True)[0]
    assert [f.target_cents for f in r.done_this_week] == [first, second]
    assert r.this_week is None and r.steps[0].week == pf.monday(local_today()) + timedelta(weeks=1)
    assert r.steps[0].price_cents > second and r.weeks <= total - 2 + 1
    assert [f.target_cents for f in r.history] == [first, second]


def test_sem_venda_vai_direto_e_caixinha(logged_client, db):
    listing = _setup(db, sold=0)
    page = logged_client.get("/precificacao")
    assert "Correção de preço" in page.text and "pode ir direto" in page.text
    ideal = pf.build(db, target_pct=pf.get_target(db), ending_90=True)[0].ideal_cents
    token = csrf_from(page.text)
    logged_client.post(f"/precificacao/correcao/{listing.id}", data={"csrf_token": token, "preco": ideal})
    fix = db.scalar(select(PriceFix))
    assert fix.target_cents == ideal and fix.week == pf.monday(local_today())
    html = logged_client.get("/precificacao?mostrar=corrigidos").text
    assert "Corrigido" in html and "Chegou ao preço ideal" in html
    logged_client.post(f"/precificacao/correcao/{listing.id}", data={"csrf_token": token, "desfazer": fix.id})
    assert db.scalar(select(PriceFix)) is None
    logged_client.post("/precificacao/correcao/margem", data={"csrf_token": token, "margem": "25", "final90": "1"})
    assert pf.get_target(db) == 25
    assert "Saia do Prejuízo" in logged_client.get("/precificacao/calculadora").text


def test_faixas_da_shopee(db):
    from app.services.marketplace_fees import DEFAULT_FEES
    from app.services.pricing_calc import Channel as PC, Costs, band_fee, evaluate
    ch = PC("Shopee", band_fee(DEFAULT_FEES["shopee"]["bands"]))
    costs = Costs(cost_cents=4000, tax_pct=6, other_cents=300)
    zones = pf.bad_zones(costs, ch, [7999, 9999, 19999])
    z = zones[0]
    assert z.ceiling == 7999 and 8500 < z.end <= 9500
    assert evaluate(costs, ch, 8400).profit_cents < evaluate(costs, ch, 7999).profit_cents  # R$ 84 rende menos
    steps = pf.weekly_steps(7000, 9990, 5, zones=zones)
    assert 7999 in steps and not any(z.contains(p) for p in steps)  # nunca para na zona ruim
    assert steps[steps.index(7999) + 1] >= z.end                     # passa a faixa de uma vez


def test_ideal_e_aviso_na_zona_ruim(db):
    from app.services.pricing_calc import Costs, evaluate, price_for
    listing = _setup(db, price=8400)  # Shopee a R$ 84,00: zona ruim
    r = pf.build(db, target_pct=10, ending_90=True)[0]
    assert r.zone_warning is not None and r.zone_warning.ceiling == 7999
    assert pf.filter_and_sort([r], show="faixa_ruim") == [r]
    # Margem que R$ 79,99 já bate, mas cujo preço com ,90 passaria de R$ 79,99: o ideal fica no teto.
    listing.price_cents = 6000
    db.commit()
    channel = pf._channels(db)(listing)[0]
    costs = Costs(cost_cents=3000)
    m_ceiling = evaluate(costs, channel, 7999).margin_pct
    target = next(t / 100 for t in range(100, 6000) if t / 100 <= m_ceiling
                  and price_for(costs, channel, margin_pct=t / 100, ending_90=True).listed_cents > 7999)
    r = pf.build(db, target_pct=target, ending_90=True)[0]
    assert r.ideal_at_ceiling and r.ideal_cents == 7999
    assert r.steps[-1].price_cents == 7999


def test_taxa_real_das_vendas_de_30_dias(db):
    """A Shopee cobrou mais que a tabela: a margem e o preço ideal usam a taxa real."""
    listing = _setup(db, price=5000, sold=0)
    base = pf.build(db, target_pct=20, ending_90=True)[0]
    assert base.real_fee_pct is None and base.fee_sales == 0  # sem venda: taxa da tabela
    for i in range(3):  # vendas conferidas em que a Shopee descontou R$ 20 de cada R$ 50 (40%)
        o = Order(channel=Channel.SHOPEE, external_id=f"R{i}", customer_short_name="A.", items_total_cents=5000,
                  ordered_at=utcnow() - timedelta(days=2), fees_known=True, marketplace_fee_cents=2000,
                  net_received_cents=3000)
        o.items.append(OrderItem(sku="CAPA", title="Capa", quantity=1, unit_price_cents=5000,
                                 product_id=listing.product_id))
        db.add(o)
    db.commit()
    r = pf.build(db, target_pct=20, ending_90=True)[0]
    assert r.fee_sales == 3 and round(r.real_fee_pct) == 40
    assert r.table_fee_pct < r.real_fee_pct           # tabela: 20% + R$ 4 = 28%
    assert r.margin_pct < base.margin_pct             # sobra menos de verdade
    assert r.ideal_cents > base.ideal_cents           # e o preço ideal sobe


def test_passo_antigo_bem_abaixo_do_preco_atual_sai_do_plano(db, user):
    listing = _setup(db, price=5000)
    pf.mark_done(db, listing, 5100, user.id)
    db.commit()
    assert pf.build(db, target_pct=20, ending_90=True)[0].done_this_week
    listing.price_cents = 7000  # o preço mudou por outro caminho
    db.commit()
    r = pf.build(db, target_pct=20, ending_90=True)[0]
    assert r.done == [] and (r.this_week is not None or not r.steps)


def test_publicidade_entra_na_margem(logged_client, db):
    listing = _setup(db, price=8000)
    sem = pf.build(db, target_pct=20, ending_90=True)[0]
    com = pf.build(db, target_pct=20, ending_90=True, ads_pct=8)[0]
    assert round(sem.margin_pct - com.margin_pct, 1) == 8.0  # 8% do preço sai da margem
    assert com.ideal_cents > sem.ideal_cents
    page = logged_client.get("/precificacao")
    assert 'name="ads"' in page.text
    logged_client.post("/precificacao/correcao/margem", data={"csrf_token": csrf_from(page.text), "margem": "20",
                                                              "ads": "8", "final90": "1"})
    assert pf.get_ads_pct(db) == 8
    assert pf.build(db, target_pct=20, ending_90=True)[0].ideal_cents == com.ideal_cents


def _ml_setup(db, price=18000, cost=9000):
    p = Product(sku="CAP-01", name="Capacete", cost_cents=cost)
    db.add(p)
    db.flush()
    listing = Listing(channel=Channel.ML, external_id="MLB1", item_id="MLB1", title="Capacete Fechado",
                      price_cents=price, status="active", product_id=p.id, synced_at=utcnow())
    db.add(listing)
    db.commit()
    return listing, p


def _ml_sale(db, p, i, price, net):
    o = Order(channel=Channel.ML, external_id=f"M{i}", customer_short_name="A.", items_total_cents=price,
              ordered_at=utcnow() - timedelta(days=3), net_received_cents=net, fees_known=True)
    o.items.append(OrderItem(sku=p.sku, title=p.name, quantity=1, unit_price_cents=price, product_id=p.id))
    db.add(o)


def test_devolucao_nao_entra_e_frete_do_ml_fica_em_reais(db):
    listing, p = _ml_setup(db)
    for i in range(3):   # ML descontou R$ 60 (R$ 21,60 de comissão + ~R$ 38 de frete) em R$ 180
        _ml_sale(db, p, i, 18000, 12000)
    _ml_sale(db, p, 9, 18000, 0)  # devolução: recebeu zero — tem que ficar de fora
    db.commit()
    r = pf.build(db, target_pct=20, ending_90=True)[0]
    assert r.fee_sales == 3                       # a devolução não entrou
    assert round(r.real_fee_pct) == 33
    # O frete virou R$ por venda (não cresce com o preço): no ideal, frete + outras tarifas ≈ R$ 38
    freight_ideal = r.ideal_calc.shipping_cents + r.ideal_calc.extra_cents
    assert 3500 <= freight_ideal <= 4000
    assert r.ideal_cents < 25000 and not r.suspicious  # nada de preço absurdo
    assert r.ideal_calc.margin_pct >= 20


def test_aviso_quando_o_ideal_passa_do_dobro(db):
    listing, p = _ml_setup(db, price=5000, cost=9000)  # custo maior que o preço
    r = pf.build(db, target_pct=20, ending_90=True)[0]
    assert r.suspicious and r.now_calc is not None and r.ideal_calc is not None


def test_lista_do_mercado_livre_sobe_ou_desconta(logged_client, db):
    import io
    import zipfile

    cheap, _p = _ml_setup(db, price=12000, cost=9000)       # abaixo da margem → sobe o preço
    p2 = Product(sku="CAP-02", name="Capacete Aberto", cost_cents=3000)
    db.add(p2)
    db.flush()
    db.add(Listing(channel=Channel.ML, external_id="MLB2", item_id="MLB2", title="Capacete Aberto",
                   price_cents=30000, status="active", product_id=p2.id, synced_at=utcnow()))  # acima → desconto
    db.commit()
    rows = pf.ml_price_list(pf.build(db, target_pct=10, ending_90=True))
    assert [r[0] for r in rows] == ["Subir o preço", "Criar desconto"]
    up, down = rows
    assert up[1] == "MLB1" and up[6] > 120 and up[7] is None and up[10] >= 10 - 0.05
    assert down[1] == "MLB2" and down[6] is None and down[7] < 300 and down[8] > 5 and down[10] >= 10 - 0.05
    resp = logged_client.get("/precificacao/correcao/lista-ml")
    assert resp.status_code == 200 and "attachment" in resp.headers["content-disposition"]
    xml = zipfile.ZipFile(io.BytesIO(resp.content)).read("xl/worksheets/sheet1.xml").decode()
    assert "Criar desconto" in xml and "MLB1" in xml
    assert "Baixar lista do Mercado Livre" in logged_client.get("/precificacao").text
