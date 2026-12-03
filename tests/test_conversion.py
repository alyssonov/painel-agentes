"""Conversão dos anúncios: visitas (foto diária) → vendas, e vendas pela publicidade."""

from datetime import timedelta

import respx
from sqlalchemy import select

from app.core.db import get_sessionmaker
from app.core.timeutil import local_today
from app.models import AdGroup, ItemViews, Listing
from app.models.enums import Channel, SyncStatus
from app.services.conversion import conversion_view
from app.core.db import utcnow
from app.sync.shopee_sync import run_shopee_sync
from tests.olist_helpers import connect_account
from tests.test_phase4 import product, sale
from tests.test_shopee_sync import _factory, _shopee_api, shopee_account  # noqa: F401 - fixture
from tests.test_shopee_auth import shopee_env  # noqa: F401 - fixture
from tests.test_ml import ml_env  # noqa: F401 - fixture


def _listing(db, channel, item_id, sku, title):
    db.add(Listing(channel=channel, external_id=item_id, item_id=item_id, sku=sku, title=title, status="active",
                   synced_at=utcnow()))


def test_conversao_por_anuncio_e_pela_publicidade(logged_client, db):
    connect_account(db)
    today = local_today()
    a, b = product(db, "CONV-A"), product(db, "CONV-B")
    _listing(db, Channel.ML, "MLB1", "CONV-A", "Baú 41 litros")
    _listing(db, Channel.ML, "MLB2", "CONV-B", "Retrovisor")
    for item, (old, new) in {"MLB1": (1000, 1400), "MLB2": (500, 700)}.items():
        db.add(ItemViews(channel=Channel.ML, item_id=item, day=today - timedelta(days=31), views=old))
        db.add(ItemViews(channel=Channel.ML, item_id=item, day=today, views=new))
    for _ in range(8):
        sale(db, a, channel=Channel.ML, hours_ago=_ + 1)
    sale(db, b, channel=Channel.ML, hours_ago=30)
    db.add(AdGroup(ad_group_id="g1", external_id="MLB1", title="Baú", units=2, sales=2))
    db.commit()
    v = conversion_view(db, channel="ml")
    ml = v.channels[0]
    assert (ml.views, ml.orders, ml.since, ml.partial) == (600, 9, today - timedelta(days=31), False)
    items = {i.item_id: i for i in v.items}
    assert items["MLB1"].conversion == 2.0 and items["MLB1"].paid_pct == 25.0
    assert items["MLB2"].views == 200 and items["MLB2"].low  # 0,5% contra média de 1,5%
    html = logged_client.get("/anuncios/conversao").text
    assert "Muita visita, pouca venda" in html and "Retrovisor" in html
    assert 'href="/anuncios/conversao"' in logged_client.get("/anuncios").text  # aba Conversão


def test_sem_fotos_suficientes(db):
    db.add(ItemViews(channel=Channel.SHOPEE, item_id="1", day=local_today(), views=10))
    db.commit()
    v = conversion_view(db, channel="shopee")
    assert v.channels[0].since is None and v.items == []


@respx.mock
def test_shopee_guarda_a_foto_do_dia(db, shopee_account):
    items = [{"item_id": 777, "item_name": "Baú", "item_sku": "B-1", "item_status": "NORMAL", "has_model": False,
              "price_info": [{"current_price": 10}], "stock_info_v2": {"summary_info": {"total_available_stock": 1}},
              "views": 321}]
    _shopee_api(respx, [], items=items)
    run = run_shopee_sync(get_sessionmaker(), client_factory=_factory)
    assert run.status == SyncStatus.OK and run.counts["visitas"] == 1, run.error
    row = db.scalar(select(ItemViews).where(ItemViews.channel == Channel.SHOPEE))
    assert (row.item_id, row.views, row.day) == ("777", 321, local_today())
    run_shopee_sync(get_sessionmaker(), client_factory=_factory)  # mesmo dia: não relê
    assert len([c for c in respx.calls if "get_item_extra_info" in str(c.request.url)]) == 1


def test_simulacao_mostra_visitas_ficticias(logged_client, db):
    from app.fake_data.seed import seed_demo
    seed_demo(db, rng_seed=1)
    db.commit()
    v = conversion_view(db, demo=True)
    assert all(c.views and c.since for c in v.channels) and v.items
    assert any(i.low for i in v.items)
    html = logged_client.get("/anuncios/conversao").text
    assert "Conversão dos anúncios" in html and "Muita visita, pouca venda" in html


@respx.mock
def test_mercado_livre_guarda_visitas_e_ja_mostra_30_dias(db, ml_env):  # noqa: F811
    import httpx
    from app.integrations.mercadolivre.auth import MLTokenProvider
    from app.integrations.mercadolivre.client import MLClient
    from app.sync.item_views import sync_ml_views
    from tests.test_ml import connect_ml

    api = "https://api.mercadolibre.com"
    connect_account(db)
    p = product(db, "VIS-1")
    _listing(db, Channel.ML, "MLB55", "VIS-1", "Bagageiro")
    db.commit()
    for _ in range(3):
        sale(db, p, channel=Channel.ML, hours_ago=5)
    respx.get(f"{api}/visits/items").mock(return_value=httpx.Response(200, json={"MLB55": 900}))
    window = respx.get(f"{api}/items/MLB55/visits/time_window").mock(
        return_value=httpx.Response(200, json={"item_id": "MLB55", "total_visits": 300, "unit": "day"}))
    account = connect_ml(db)
    client = MLClient(MLTokenProvider(get_sessionmaker()), sleep=lambda _s: None)
    assert sync_ml_views(db, client, account, "123", utcnow()) == 1
    snaps = {s.day: s.views for s in db.scalars(select(ItemViews).where(ItemViews.item_id == "MLB55"))}
    assert snaps == {local_today(): 900, local_today() - timedelta(days=30): 600}
    assert window.calls.last.request.url.params["last"] == "30"
    assert sync_ml_views(db, client, account, "123", utcnow()) == 0  # já lido hoje
    item = conversion_view(db, channel="ml").items[0]
    assert (item.views, item.orders) == (300, 3) and item.conversion == 1.0
