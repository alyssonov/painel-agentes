"""Relatório do ano (16/12/2026): vendas lidas direto do Mercado Livre e da Shopee."""

from datetime import date, datetime, timedelta

import httpx
import respx

from app.core.db import utcnow
from app.core.timeutil import local_today
from app.integrations.mercadolivre.client import BASE_URL, MLClient
from app.models import AdDaily, AdsBilling, Expense, Listing, Product, ProductCostChange, YearSale
from app.models.enums import Channel
from app.services.store_settings import set_setting
from app.services.year_report import loading, year_report
from app.sync.year_history import fetch_ml, fetch_ml_billing, fetch_shopee, fetch_shopee_ads, progress_key, read_progress, year_bounds
from tests.test_shopee_client import FakeTokens

YEAR = local_today().year


def _ml_order(oid, *, pack=None, status="paid", shipment=None, day=None, price=50.0, qty=2, fee=7.5, sku="CAN-01"):
    day = day or f"{YEAR}-01-10T10:00:00.000-03:00"
    return {"id": oid, "pack_id": pack, "status": status, "date_created": day,
            "shipping": {"id": shipment} if shipment else {},
            "order_items": [{"item": {"id": "MLB1", "variation_id": None, "seller_sku": sku, "title": "Caneca"},
                             "quantity": qty, "unit_price": price, "sale_fee": fee}]}


class FakeML:
    def __init__(self, orders, costs):
        self.orders, self.costs, self.calls = orders, costs, []

    def iter_orders(self, seller_id, *, created_from, created_to=None):
        self.calls.append((created_from, created_to))
        return iter(self.orders if len(self.calls) == 1 else [])

    def get_shipment_costs(self, shipment_id):
        return self.costs.get(shipment_id)


def test_mercado_livre_guarda_pedidos_frete_uma_vez_por_envio_e_tira_cancelados(db):
    orders = [_ml_order(1, pack=900, shipment=55), _ml_order(2, pack=900, shipment=55, price=10.0, qty=1),
              _ml_order(3, status="cancelled", shipment=56)]
    db.add(YearSale(channel=Channel.ML, order_ref="3", pack_ref="3", sold_at=datetime(YEAR, 1, 5), items=[]))
    db.commit()
    client = FakeML(orders, {"55": {"senders": [{"user_id": 42, "cost": 19.9}, {"user_id": 7, "cost": 3}]}})
    counts = fetch_ml(db, client, "42", YEAR, year_bounds(YEAR)[0] + timedelta(days=70))
    assert counts == {"ml_pedidos": 2, "ml_fretes": 1}
    rows = {r.order_ref: r for r in db.query(YearSale).all()}
    assert set(rows) == {"1", "2"}  # o cancelado saiu
    assert rows["1"].revenue_cents == 10000 and rows["1"].units == 2 and rows["1"].fee_cents == 1500
    assert rows["1"].pack_ref == "900" and rows["1"].items[0]["sku"] == "CAN-01"
    assert sorted(r.shipping_cents for r in rows.values()) == [0, 1990]  # frete do envio entra uma vez
    # Duas fatias de 1 mês por rodada; o andamento fica guardado para a próxima.
    assert len(client.calls) == 2 and client.calls[0][0] == year_bounds(YEAR)[0]
    assert read_progress(db, YEAR, Channel.ML) == client.calls[1][1]


def test_ano_ja_lido_rele_so_os_ultimos_dias(db):
    first, last = year_bounds(YEAR)
    now = first + timedelta(days=100)
    set_setting(db, progress_key(YEAR, Channel.ML), now.isoformat())
    db.commit()
    client = FakeML([], {})
    fetch_ml(db, client, "42", YEAR, now)
    assert client.calls == [(now - timedelta(days=3), now)]


class FakeShopee:
    def __init__(self):
        self.windows = []

    def iter_order_sns(self, start, end, *, field):
        assert field == "create_time"
        self.windows.append((start, end))
        return iter(["SN1", "SN2"] if len(self.windows) == 1 else [])

    def get_order_details(self, sns, fields):
        ts = int((year_bounds(YEAR)[0] + timedelta(days=3)).timestamp())
        return [{"order_sn": "SN1", "order_status": "COMPLETED", "create_time": ts,
                 "item_list": [{"item_id": 5, "model_id": 0, "item_sku": "GAR-01", "item_name": "Garrafa",
                                "model_quantity_purchased": 3, "model_discounted_price": 20.0}]},
                {"order_sn": "SN2", "order_status": "CANCELLED", "create_time": ts, "item_list": []}]

    def get_escrow_detail(self, order_sn):
        return {"order_income": {"commission_fee": 6.0, "service_fee": 3.0, "escrow_amount": 45.0,
                                 "final_shipping_fee": -4.5}}


def test_shopee_le_em_fatias_de_15_dias_e_le_tarifas(db):
    client = FakeShopee()
    counts = fetch_shopee(db, client, YEAR, year_bounds(YEAR)[0] + timedelta(days=200))
    assert counts == {"shopee_pedidos": 1, "shopee_taxas": 1}
    assert len(client.windows) == 4 and all(e - s == timedelta(days=15) for s, e in client.windows)
    row = db.query(YearSale).one()
    assert (row.order_ref, row.revenue_cents, row.units) == ("SN1", 6000, 3)
    assert (row.fee_cents, row.net_cents, row.shipping_cents) == (900, 4500, 450)


@respx.mock
def test_cliente_do_ml_filtra_ate_a_data_e_le_custo_do_envio():
    search = respx.get(f"{BASE_URL}/orders/search").mock(return_value=httpx.Response(
        200, json={"results": [], "paging": {"total": 0}}))
    costs = respx.get(f"{BASE_URL}/shipments/55/costs").mock(return_value=httpx.Response(
        200, json={"senders": [{"user_id": 42, "cost": 8.19}]}))
    with MLClient(FakeTokens(), sleep=lambda _s: None) as client:
        list(client.iter_orders("42", created_from=datetime(YEAR, 1, 1), created_to=datetime(YEAR, 2, 1)))
        assert client.get_shipment_costs("55")["senders"][0]["cost"] == 8.19
    params = search.calls[0].request.url.params
    assert params["order.date_created.from"].startswith(f"{YEAR}-01-01") and params["order.date_created.to"].startswith(f"{YEAR}-02-01")
    assert costs.calls[0].request.headers["x-format-new"] == "true"


def _sale(ref, day, items, channel=Channel.ML, fee=1000, shipping=500, pack=None):
    revenue = sum(i["qty"] * i["price_cents"] for i in items)
    return YearSale(channel=channel, order_ref=ref, pack_ref=pack or ref, sold_at=day, revenue_cents=revenue,
                    units=sum(i["qty"] for i in items), fee_cents=fee, shipping_cents=shipping, items=items)


def test_relatorio_soma_o_ano_com_custo_da_epoca_kit_e_despesas(db):
    a = Product(sku="A1", name="Caneca", cost_cents=2000)
    b = Product(sku="B2", name="Tampa", cost_cents=300)
    db.add_all([a, b])
    db.flush()
    db.add(Listing(channel=Channel.ML, external_id="MLB1", item_id="MLB1", product_id=a.id, title="Caneca", status="active",
                   synced_at=datetime(YEAR, 1, 1)))
    # O custo de A subiu em março: venda de janeiro usa o custo antigo (1.500).
    db.add(ProductCostChange(product_id=a.id, old_cost_cents=1500, new_cost_cents=2000, changed_at=datetime(YEAR, 3, 1)))
    jan, fev = datetime(YEAR, 1, 15, 15), datetime(YEAR, 2, 10, 15)
    db.add_all([
        _sale("1", jan, [{"item_id": "MLB1", "sku": "x", "title": "Caneca", "qty": 2, "price_cents": 5000}]),
        _sale("2", fev, [{"item_id": "MLB9", "sku": "2x A1/1x B2", "title": "Kit", "qty": 1, "price_cents": 9000}],
              channel=Channel.SHOPEE, fee=1800, shipping=0),
        _sale("3", fev, [{"item_id": "MLB8", "sku": "SEM", "title": "Sem custo", "qty": 1, "price_cents": 1000}],
              fee=None, shipping=None),
    ])
    db.add(Expense(name="Aluguel", category="aluguel", amount_cents=10000, recurring=True, start_month=date(YEAR, 1, 1)))
    db.add(AdDaily(campaign_id="c1", day=date(YEAR, 2, 3), cost_cents=700, channel=Channel.ML))
    set_setting(db, "tax_rate_pct", 10)
    db.commit()
    r = year_report(db, YEAR)
    jan_row, fev_row = r.months[0], r.months[1]
    assert jan_row.revenue == 10000 and jan_row.cost == 3000 and jan_row.taxes == 1000
    assert fev_row.cost == 2 * 1500 + 300  # kit: 2 × A (ainda o custo antigo) + 1 × B
    assert fev_row.ads == 700 and fev_row.expenses == 10000
    assert r.total.orders == 3 and r.total.revenue == 20000
    assert r.coverage.missing_cost == 1 and r.coverage.fees_pending == 1
    assert len(r.months) == local_today().month and sum(m.expenses for m in r.months) == 10000 * local_today().month
    assert [name for name, _ in r.channels] == ["Mercado Livre", "Shopee"]
    assert r.products[0].title == "Caneca" and r.products[0].units == 2
    assert jan_row.profit == 10000 - 1000 - 500 - 1000 - 3000 - 10000
    assert loading(r, utcnow(), [Channel.ML])  # sem andamento guardado: ainda lendo


def test_pagina_do_relatorio_do_ano(db, logged_client):
    db.add(_sale("1", datetime(YEAR, 1, 15, 15), [{"item_id": "X", "sku": "Z", "title": "Caneca", "qty": 1, "price_cents": 5000}]))
    db.commit()
    html = logged_client.get("/relatorios/ano").text
    assert "Relatório do ano" in html and "Mês a mês" in html and "Janeiro" in html and "Total " + str(YEAR) in html
    assert "Conecte o Mercado Livre e a Shopee" in html
    assert 'href="/relatorios/ano"' in logged_client.get("/relatorios").text


class FakeBilling:
    """Fatura do ML: um período fechado e um aberto (Product Ads = PADS)."""

    def __init__(self):
        self.summaries = []

    def get_billing_periods(self, limit):
        return [{"key": "2026-01-01", "period_status": "CLOSED", "period": {"date_from": "2025-12-19", "date_to": "2026-01-18"}},
                {"key": "2026-02-01", "period_status": "OPEN", "period": {"date_from": "2026-01-19", "date_to": "2026-02-18"}}]

    def get_billing_summary(self, key):
        self.summaries.append(key)
        return {"bill_includes": {
            "charges": [{"label": "Campanhas de publicidade - Product Ads", "amount": 310.0, "type": "PADS"},
                        {"label": "Tarifa de venda", "amount": 999.0, "type": "CV"}],
            "bonuses": [{"label": "Devolução Product Ads", "amount": 10.0, "type": "PADS"}]}}


def test_fatura_do_ml_guarda_publicidade_por_periodo_uma_vez_por_dia(db):
    client, now = FakeBilling(), utcnow()
    assert fetch_ml_billing(db, client, now) == {"ml_fatura": 2}
    rows = {r.period_key: r for r in db.query(AdsBilling)}
    assert rows["2026-01-01"].cost_cents == 30000 and rows["2026-01-01"].closed
    assert rows["2026-02-01"].date_from == date(2026, 1, 19) and not rows["2026-02-01"].closed
    assert fetch_ml_billing(db, client, now + timedelta(hours=1)) == {}  # já leu hoje
    client.summaries.clear()
    fetch_ml_billing(db, client, now + timedelta(days=1))
    assert client.summaries == ["2026-02-01"]  # período fechado não é relido


def test_relatorio_usa_a_fatura_do_ml_dividida_pelos_dias(db):
    # Período de 19/12 a 18/01 (31 dias, R$ 310): 18 dias caem em janeiro = R$ 180.
    db.add(AdsBilling(channel=Channel.ML, period_key="x", date_from=date(YEAR - 1, 12, 19), date_to=date(YEAR, 1, 18),
                      cost_cents=31000, closed=True))
    db.add(AdDaily(campaign_id="c1", day=date(YEAR, 1, 5), cost_cents=999, channel=Channel.ML))  # coberto pela fatura
    db.add(AdDaily(campaign_id="shopee", day=date(YEAR, 1, 5), cost_cents=400, channel=Channel.SHOPEE))
    db.commit()
    r = year_report(db, YEAR)
    assert r.months[0].ads == 18000 + 400
    assert r.coverage.ads_since == {Channel.ML: date(YEAR, 1, 1), Channel.SHOPEE: date(YEAR, 1, 5)}


class FakeShopeeAds:
    def __init__(self):
        self.calls = []

    def get_ads_daily(self, start, end):
        self.calls.append((start, end))
        return [{"date": end.strftime("%d-%m-%Y"), "expense": 12.5}]


def test_shopee_ads_volta_ate_6_meses_um_mes_por_vez(db):
    client = FakeShopeeAds()
    for _ in range(5):
        fetch_shopee_ads(db, client)
    limit = local_today() - timedelta(days=179)
    assert client.calls[0][1] == local_today() and client.calls[-1][0] == limit
    assert all((end - start).days <= 29 and start < end for start, end in client.calls)
    assert fetch_shopee_ads(db, client) == {"shopee_ads": 0} and len(client.calls) == 6
    assert db.query(AdDaily).filter_by(channel=Channel.SHOPEE).count() == 6


def test_cliente_do_ml_le_a_fatura():
    with respx.mock(base_url=BASE_URL) as mock:
        periods = mock.get("/billing/integration/monthly/periods").mock(
            return_value=httpx.Response(200, json={"results": [{"key": "2026-01-01"}]}))
        summary = mock.get("/billing/integration/periods/key/2026-01-01/summary/details").mock(
            return_value=httpx.Response(200, json={"bill_includes": {"charges": []}}))
        with MLClient(FakeTokens()) as client:
            assert client.get_billing_periods(12) == [{"key": "2026-01-01"}]
            assert client.get_billing_summary("2026-01-01") == {"bill_includes": {"charges": []}}
        params = periods.calls[0].request.url.params
        assert params["group"] == "ML" and params["document_type"] == "BILL" and params["limit"] == "12"
        assert summary.called


def test_parada_da_busca_aparece_na_pagina(db, logged_client, monkeypatch):
    from app.integrations.errors import IntegrationError
    from app.sync import year_history

    class Boom:
        def __enter__(self):
            raise IntegrationError("sem permissão")

        def __exit__(self, *a):
            return False

    class Acc:
        access_token_enc, external_id = "x", "42"

    monkeypatch.setattr(year_history, "get_ml_account", lambda _db: Acc())
    monkeypatch.setattr(year_history, "get_shopee_account", lambda _db: None)
    from sqlalchemy.orm import sessionmaker
    factory = sessionmaker(bind=db.get_bind())
    assert year_history.run_year_history(factory, YEAR, ml_factory=Boom)["ml_erro"] == 1
    db.expire_all()
    from app.services.store_settings import get_setting
    assert get_setting(db, year_history.error_key(YEAR, Channel.ML)) == "sem permissão"


def test_erro_no_relatorio_mostra_o_motivo(db, logged_client, monkeypatch):
    import app.services.year_report as yr

    def boom(*a, **k):
        raise RuntimeError("no such table: ads_billing")

    monkeypatch.setattr(yr, "year_report", boom)
    r = logged_client.get("/relatorios/ano")
    assert r.status_code == 200 and "Feche a janela preta" in r.text and "no such table" in r.text


def test_venda_do_ml_com_frete_ainda_nao_lido_conta_como_pendente(db):
    db.add(YearSale(channel=Channel.ML, order_ref="9", pack_ref="9", sold_at=datetime(YEAR, 1, 5, 15), revenue_cents=1000,
                    units=1, fee_cents=100, shipment_id="4455", shipping_cents=None,
                    items=[{"item_id": "X", "sku": "Z", "title": "T", "qty": 1, "price_cents": 1000}]))
    db.commit()
    assert year_report(db, YEAR).coverage.fees_pending == 1


def test_pagina_sem_os_quadros_tirados_e_com_despesa_mes_a_mes(db, logged_client):
    """17/12/2026: na página ficou só "Informar despesa mês a mês" (sem custos, publicidade e fatura)."""
    from app.models import IntegrationAccount
    db.add(IntegrationAccount(provider="ml", access_token_enc="x", external_id="1", account_name="a"))
    db.commit()
    fetch_ml_billing(db, FakeBilling(), utcnow())
    db.add(_sale("1", datetime(YEAR, 1, 15, 15), [{"item_id": "MLB7", "sku": "A", "title": "A", "qty": 1, "price_cents": 5000}]))
    db.commit()
    html = logged_client.get("/relatorios/ano").text
    assert "De onde vem a publicidade" not in html and "Publicidade mês a mês" not in html
    assert 'id="custos-faltando"' not in html and "Informar despesa mês a mês" in html


def test_fatura_com_zero_nao_apaga_o_mercado_ads(db):
    db.add(AdsBilling(channel=Channel.ML, period_key="x", date_from=date(YEAR, 1, 1), date_to=date(YEAR, 1, 31),
                      cost_cents=0, closed=True))
    db.add(AdDaily(campaign_id="c1", day=date(YEAR, 1, 5), cost_cents=999, channel=Channel.ML))
    db.commit()
    assert year_report(db, YEAR).months[0].ads == 999


def test_fatura_com_erro_tenta_de_novo_na_rodada_seguinte(db):
    from app.integrations.errors import IntegrationError

    class Denied(FakeBilling):
        def get_billing_periods(self, limit):
            raise IntegrationError("sem permissão")

    now = utcnow()
    assert fetch_ml_billing(db, Denied(), now) == {"ml_fatura_erro": 1}
    assert fetch_ml_billing(db, FakeBilling(), now + timedelta(minutes=10)) == {"ml_fatura": 2}


def test_por_marketplace_mostra_tarifas_ainda_nao_lidas(db, logged_client):
    db.add(YearSale(channel=Channel.SHOPEE, order_ref="S1", pack_ref="S1", sold_at=datetime(YEAR, 1, 5, 15), revenue_cents=1000,
                    units=1, fee_cents=None, items=[{"item_id": 1, "sku": "Z", "title": "T", "qty": 1, "price_cents": 1000}]))
    db.commit()
    assert year_report(db, YEAR).coverage.fees_pending_by == {Channel.SHOPEE: 1}
    assert "faltam 1 venda" in logged_client.get("/relatorios/ano").text


def test_publicidade_por_mes_e_marketplace(db, logged_client):
    db.add(AdDaily(campaign_id="shopee", day=date(YEAR, 1, 5), cost_cents=400, channel=Channel.SHOPEE))
    db.add(AdDaily(campaign_id="c1", day=date(YEAR, 1, 6), cost_cents=250, channel=Channel.ML))
    db.add(_sale("1", datetime(YEAR, 1, 15, 15), [{"item_id": "X", "sku": "Z", "title": "T", "qty": 1, "price_cents": 5000}]))
    db.commit()
    assert year_report(db, YEAR).months[0].ads_by == {Channel.SHOPEE: 400, Channel.ML: 250}


def test_publicidade_lancada_a_mao_substitui_o_mes(db, logged_client):
    from app.services.store_settings import get_setting
    from app.services.year_report import manual_key
    db.add(AdDaily(campaign_id="shopee", day=date(YEAR, 1, 5), cost_cents=400, channel=Channel.SHOPEE))
    db.commit()
    html = logged_client.get("/relatorios/ano").text
    token = html.split('name="csrf_token" value="')[1].split('"')[0]
    r = logged_client.post("/relatorios/ano/publicidade", data={"csrf_token": token, "ano": str(YEAR), "shopee_01": "1.234,50",
                                                                "ml_01": ""}, follow_redirects=False)
    assert r.status_code == 303
    db.expire_all()
    assert get_setting(db, manual_key(YEAR)) == {"shopee": {f"{YEAR}-01": 123450}}
    month = year_report(db, YEAR).months[0]
    assert month.ads_by == {"shopee": 123450} and month.ads == 123450


def test_mais_vendidos_por_valor_ou_unidades(db, logged_client):
    db.add_all([
        _sale("1", datetime(YEAR, 1, 15, 15), [{"item_id": "A", "sku": "CARO", "title": "Caro", "qty": 1, "price_cents": 90000}]),
        _sale("2", datetime(YEAR, 1, 16, 15), [{"item_id": "B", "sku": "BARATO", "title": "Barato", "qty": 9, "price_cents": 1000}]),
    ])
    db.commit()
    assert year_report(db, YEAR).products[0].title == "Caro"
    assert year_report(db, YEAR, top_by="unidades").products[0].title == "Barato"
    # Folha impressa: as duas listas de 5, sempre.
    both = year_report(db, YEAR)
    assert both.top_units[0].title == "Barato" and both.top_value[0].title == "Caro"
    page = logged_client.get("/relatorios/ano").text
    assert "5 mais vendidos em unidades" in page and "5 mais vendidos em valor" in page
    html = logged_client.get("/relatorios/ano?mais=unidades").text
    assert html.index("Barato") < html.index("Caro") and 'mais=unidades#year-top-title" aria-current="true"' in html


def test_lista_de_vendas_sem_custo_e_custo_digitado(db, logged_client):
    from app.services.year_report import manual_costs
    p = Product(sku="TEM", name="Tem cadastro", cost_cents=0)
    db.add(p)
    db.flush()
    db.add_all([
        _sale("1", datetime(YEAR, 1, 15, 15), [{"item_id": "MLB7", "sku": "TEM", "title": "Tem cadastro", "qty": 1, "price_cents": 5000}]),
        _sale("2", datetime(YEAR, 1, 16, 15), [{"item_id": "MLB8", "sku": "XYZ", "title": "Sumido", "qty": 2, "price_cents": 3000}]),
    ])
    db.commit()
    r = year_report(db, YEAR)
    rows = {m.title: m for m in r.missing}
    assert rows["Tem cadastro"].product_id == p.id and rows["Sumido"].product_id is None
    assert rows["Sumido"].units == 2 and rows["Sumido"].key == "ml:MLB8"
    token = logged_client.get("/relatorios/ano").text.split('name="csrf_token" value="')[1].split('"')[0]
    logged_client.post("/relatorios/ano/custos", data={"csrf_token": token, "ano": str(YEAR), "chave_1": "ml:MLB8",
                                                       "custo_1": "10,00"}, follow_redirects=False)
    db.expire_all()
    assert manual_costs(db) == {"ml:MLB8": 1000}
    r = year_report(db, YEAR)
    assert r.coverage.missing_cost == 1 and r.months[0].cost == 2000


def test_despesa_digitada_por_mes(db, logged_client):
    from app.services.store_settings import get_setting
    from app.services.year_report import expenses_key
    db.add(Expense(name="Aluguel", category="aluguel", amount_cents=10000, recurring=True, start_month=date(YEAR, 1, 1)))
    db.commit()
    html = logged_client.get("/relatorios/ano").text
    token = html.split('name="csrf_token" value="')[1].split('"')[0]
    logged_client.post("/relatorios/ano/despesas", data={"csrf_token": token, "ano": str(YEAR), "despesa_01": "50,00",
                                                         "despesa_02": ""}, follow_redirects=False)
    db.expire_all()
    assert get_setting(db, expenses_key(YEAR)) == {f"{YEAR}-01": 5000}
    r = year_report(db, YEAR)
    assert r.months[0].expenses == 5000 and r.months[0].expenses_registered == 10000
    if len(r.months) > 1:
        assert r.months[1].expenses == 10000


def test_mes_a_mes_filtra_por_marketplace(db, logged_client):
    db.add_all([
        _sale("1", datetime(YEAR, 1, 15, 15), [{"item_id": "A", "sku": "Z", "title": "T", "qty": 1, "price_cents": 5000}]),
        _sale("S1", datetime(YEAR, 1, 15, 15), [{"item_id": 9, "sku": "Z", "title": "T", "qty": 1, "price_cents": 7000}],
              channel=Channel.SHOPEE),
    ])
    db.add(AdDaily(campaign_id="shopee", day=date(YEAR, 1, 5), cost_cents=400, channel=Channel.SHOPEE))
    db.add(AdDaily(campaign_id="c1", day=date(YEAR, 1, 6), cost_cents=250, channel=Channel.ML))
    db.add(Expense(name="Aluguel", category="aluguel", amount_cents=10000, recurring=True, start_month=date(YEAR, 1, 1)))
    db.commit()
    shopee = year_report(db, YEAR, channel=Channel.SHOPEE)
    assert shopee.months[0].revenue == 7000 and shopee.months[0].ads == 400 and shopee.months[0].expenses == 0
    assert year_report(db, YEAR).months[0].revenue == 12000
    html = logged_client.get("/relatorios/ano?canal=shopee").text
    assert "Só as vendas e a publicidade da Shopee" in html and 'canal=shopee#year-months-title" aria-current="true"' in html
    assert "R$ 70,00" in html


def test_imposto_digitado_por_mes(db, logged_client):
    """Imposto do mês informado substitui o calculado e é dividido entre os marketplaces (17/12/2026)."""
    from app.services.store_settings import get_setting, set_setting
    from app.services.year_report import taxes_key
    set_setting(db, "tax_rate_pct", "10")
    db.add_all([
        _sale("1", datetime(YEAR, 1, 15, 15), [{"item_id": "MLB7", "sku": "A", "title": "A", "qty": 1, "price_cents": 30000}]),
        _sale("2", datetime(YEAR, 1, 16, 15), [{"item_id": "9", "sku": "B", "title": "B", "qty": 1, "price_cents": 10000}],
              channel=Channel.SHOPEE),
    ])
    db.commit()
    assert year_report(db, YEAR).months[0].taxes == 4000
    html = logged_client.get("/relatorios/ano").text
    assert "Informar imposto mês a mês" in html and 'placeholder="40,00"' in html
    token = html.split('name="csrf_token" value="')[1].split('"')[0]
    r = logged_client.post("/relatorios/ano/impostos", data={"csrf_token": token, "ano": str(YEAR), "imposto_01": "20,00"},
                           follow_redirects=False)
    assert r.status_code == 303
    db.expire_all()
    assert get_setting(db, taxes_key(YEAR)) == {f"{YEAR}-01": 2000}
    rep = year_report(db, YEAR)
    assert rep.months[0].taxes == 2000 and rep.months[0].taxes_calculated == 4000
    assert dict(rep.channels)["Mercado Livre"].taxes == 1500 and dict(rep.channels)["Shopee"].taxes == 500
    assert year_report(db, YEAR, channel=Channel.SHOPEE).months[0].taxes == 500


def test_mais_vendidos_com_o_nome_do_olist(db):
    """O nome vem do cadastro (Olist), e o mesmo produto no ML e na Shopee soma junto (17/12/2026)."""
    db.add(Product(sku="ABC", name="Retrovisor CG 160 (Olist)", cost_cents=1000))
    db.add_all([
        _sale("1", datetime(YEAR, 1, 15, 15), [{"item_id": "MLB7", "sku": "ABC", "title": "Retrovisor anúncio ML", "qty": 2, "price_cents": 5000}]),
        _sale("2", datetime(YEAR, 1, 16, 15), [{"item_id": "9", "sku": "ABC", "title": "Retrovisor anúncio Shopee", "qty": 1, "price_cents": 5000}],
              channel=Channel.SHOPEE),
    ])
    db.commit()
    top = year_report(db, YEAR).products
    assert [(p.title, p.units) for p in top] == [("Retrovisor CG 160 (Olist)", 3)]
