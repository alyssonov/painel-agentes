"""Compatibilidade de autopeças lida do Mercado Livre (só leitura). API simulada."""

import httpx
import respx
from sqlalchemy import select

from app.core.db import utcnow
from app.models import Alert, Listing, ListingCompat, Product
from app.models.enums import AlertStatus
from app.models.product_extra import ProductExtra
from app.core.db import get_sessionmaker
from app.integrations.mercadolivre.auth import MLTokenProvider
from app.integrations.mercadolivre.client import MLClient
from app.sync.ml_compat import sync_compatibilities, vehicle_parts, vehicles_to_compat

from tests.test_ml import connect_ml, ml_env  # noqa: F401 - fixture

API = "https://api.mercadolibre.com"


def test_nome_do_veiculo_vira_marca_modelo_ano():
    assert vehicle_parts("Honda CG 160 Fan 2018") == ("Honda", "CG 160 Fan", 2018)
    assert vehicle_parts("Royal Enfield Himalayan 411 2022") == ("Royal Enfield", "Himalayan 411", 2022)
    assert vehicles_to_compat(["Honda CG 160 Fan 2016", "Honda CG 160 Fan 2020", "Yamaha Factor 150 2017"]) == [
        {"marca": "Honda", "modelo": "CG 160 Fan", "de": 2016, "ate": 2020},
        {"marca": "Yamaha", "modelo": "Factor 150", "de": 2017, "ate": 2017}]


@respx.mock
def test_le_compatibilidade_preenche_cadastro_vazio_e_avisa(db, ml_env):  # noqa: F811

    vazio = Product(sku="PAST-1", name="Pastilha", cost_cents=100)
    escrito = Product(sku="RET-1", name="Retentor", cost_cents=100)
    db.add_all([vazio, escrito])
    db.flush()
    db.add(ProductExtra(product_id=escrito.id, compatibility=[{"marca": "Honda", "modelo": "Biz 125"}]))
    for item, prod in (("MLB111", vazio), ("MLB222", escrito)):
        db.add(Listing(channel="ml", external_id=item, item_id=item, sku=prod.sku, product_id=prod.id,
                       title=prod.name, price_cents=1000, status="active", synced_at=utcnow()))
    db.commit()
    respx.get(f"{API}/items/MLB111/compatibilities").mock(return_value=httpx.Response(200, json={"products": [
        {"id": "a1", "domain_id": "MLB-MOTORCYCLES", "catalog_product_id": "MLB1",
         "catalog_product_name": "Honda CG 160 Fan 2016", "source": "SELLER"},
        {"id": "a2", "domain_id": "MLB-MOTORCYCLES", "catalog_product_id": "MLB2",
         "catalog_product_name": "Honda CG 160 Fan 2019", "source": "SELLER"},
        {"id": None, "domain_id": None, "catalog_product_id": None, "catalog_product_name": "Yamaha",
         "source": "SELLER", "reputation": None, "total": 5}]}))
    respx.get(f"{API}/items/MLB222/compatibilities").mock(return_value=httpx.Response(200, json={"products": [
        {"id": "b1", "catalog_product_name": "Honda Pop 110 2020", "source": "SELLER"}]}))
    respx.get(url__regex=r".*/users/\d+/items/search").mock(side_effect=lambda r: httpx.Response(200, json={
        "results": ["MLB222"] if r.url.params.get("tags") == "incomplete_compatibilities" else [],
        "paging": {"total": 1 if r.url.params.get("tags") == "incomplete_compatibilities" else 0}})
        if r.url.params.get("tags") else httpx.Response(200, json={"results": [], "paging": {"total": 0}}))
    account = connect_ml(db)
    client = MLClient(MLTokenProvider(get_sessionmaker()), sleep=lambda _s: None)
    assert sync_compatibilities(db, client, account, "123456", utcnow()) == 2
    rows = {r.item_id: r for r in db.scalars(select(ListingCompat))}
    assert rows["MLB111"].total == 7 and rows["MLB111"].vehicles == ["Honda CG 160 Fan 2016", "Honda CG 160 Fan 2019"]
    assert {"marca": "Yamaha", "total": 5} in rows["MLB111"].brands
    assert rows["MLB222"].incomplete and not rows["MLB111"].incomplete
    extras = {e.product_id: e for e in db.scalars(select(ProductExtra))}
    assert extras[vazio.id].compatibility == [{"marca": "Honda", "modelo": "CG 160 Fan", "de": 2016, "ate": 2019}]
    assert extras[escrito.id].compatibility == [{"marca": "Honda", "modelo": "Biz 125"}]  # não sobrescreve
    alert = db.scalar(select(Alert).where(Alert.source == "compatibilidade", Alert.status == AlertStatus.OPEN))
    assert "1 anúncio(s) sem a compatibilidade" in alert.title
    assert all(c.request.method == "GET" for c in respx.calls if "compatibilities" in str(c.request.url))
