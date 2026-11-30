"""Moto digitada → veículos do catálogo (Shopee e Mercado Livre) → anúncio, só depois de aprovar."""

import json

import httpx
import pytest
import respx

from app.config import get_settings
from app.core import actions
from app.core.db import utcnow
from app.integrations.errors import IntegrationError
from app.integrations.tokens import TokenSet, store_tokens
from app.models import IntegrationAccount, Listing, ListingCompat
from app.models.enums import ActionStatus, Provider
from app.services.bulk_listings import propose
from app.services.vehicles import ml_families, shopee_vehicles
from tests.test_shopee_auth import shopee_env  # noqa: F401 - fixture


class FakeShopee:
    def get_vehicles(self, level, **ids):
        if level == "Brand":
            return [{"brand_id": 1, "brand_name": "Honda"}, {"brand_id": 2, "brand_name": "Yamaha"}]
        if level == "Model":
            return [{"model_id": 10, "model_name": "CG 160"}, {"model_id": 11, "model_name": "CG 160 Fan"}]
        return [{"year_id": 100 + y, "year_name": str(y)} for y in range(2014, 2026)]


def test_shopee_acha_pelo_nome_sem_acento_e_filtra_anos():
    assert shopee_vehicles(FakeShopee(), "honda", "cg 160", 2016, 2017) == [
        {"brand_id": 1, "model_id": 10, "year_id": 2116}, {"brand_id": 1, "model_id": 10, "year_id": 2117}]
    assert shopee_vehicles(FakeShopee(), "Honda", "CG 160 Fan", None, None) == [{"brand_id": 1, "model_id": 11}]
    with pytest.raises(IntegrationError):
        shopee_vehicles(FakeShopee(), "Suzuki", "Yes", None, None)


class FakeML:
    def __init__(self, domain="MLB-CARS_AND_VANS"):
        self.domain = domain

    def get_item(self, item_id):
        return {"id": item_id, "site_id": "MLB", "domain_id": "MLB-MOTORCYCLE_BRAKE_PADS"}

    def get_compat_domains(self, site):
        return [{"domain_id": "MLB-MOTORCYCLE_BRAKE_PADS",
                 "compatibilities": [{"compatible_domain_id": self.domain, "type": "EXTENSION"}]}]

    def get_catalog_domain(self, domain):
        return {"attributes": [{"id": "BRAND", "name": "Marca"}, {"id": "MOTORCYCLE_MODEL", "name": "Modelo"},
                               {"id": "YEAR", "name": "Ano"}]}


def test_ml_monta_familias_por_ano_no_dominio_da_peca():
    fams = ml_families(FakeML(), "MLB1", "Honda", "CG 160", 2016, 2017)
    assert [f["attributes"][2] for f in fams] == [{"id": "VEHICLE_YEAR", "value_name": "2016"},
                                                  {"id": "VEHICLE_YEAR", "value_name": "2017"}]
    moto = ml_families(FakeML("MLB-MOTORCYCLES"), "MLB1", "Honda", "CG 160", None, None)
    assert moto == [{"domain_id": "MLB-MOTORCYCLES", "attributes": [{"id": "BRAND", "value_name": "Honda"},
                                                                    {"id": "MOTORCYCLE_MODEL", "value_name": "CG 160"}]}]


@respx.mock
def test_aprovado_adiciona_na_shopee_somando_aos_atuais(db, shopee_env, monkeypatch):  # noqa: F811
    monkeypatch.setenv("DRY_RUN", "false")
    get_settings.cache_clear()
    account = IntegrationAccount(provider=Provider.SHOPEE, account_name="Shopee", external_id="54804", extra={})
    store_tokens(account, TokenSet(access_token="a", refresh_token="r", expires_in=14400))
    db.add(account)
    s = Listing(channel="shopee", external_id="777", item_id="777", title="Pastilha", price_cents=1000,
                status="active", synced_at=utcnow())
    db.add(s)
    db.add(ListingCompat(channel="shopee", item_id="777", total=1, brands=[], vehicles=[],
                         vehicle_ids=[{"brand_id": 2, "model_id": 20}]))
    db.commit()
    base = "https://partner.shopeemobile.com/api/v2/product"
    respx.get(f"{base}/get_vehicle_list_by_compatibility_detail").mock(side_effect=lambda r: httpx.Response(200, json={
        "error": "", "response": {"vehicle_list": FakeShopee().get_vehicles(r.url.params["compatibility_details"])}}))
    update = respx.post(f"{base}/update_item").mock(return_value=httpx.Response(200, json={"error": "", "response": {}}))
    assert propose(db, "compat_veiculo", [s.id], vehicle={"marca": "Honda", "modelo": "CG 160", "de": 2024,
                                                          "ate": 2025}).created == 1
    db.commit()
    from sqlalchemy import select
    from app.models import Action
    action = db.scalar(select(Action))
    actions.approve(db, action, actor="user:1")
    assert action.status == ActionStatus.EXECUTED, action.result
    sent = json.loads(update.calls[0].request.content)["compatibility_info"]["vehicle_info_list"]
    assert sent == [{"brand_id": 2, "model_id": 20}, {"brand_id": 1, "model_id": 10, "year_id": 2124},
                    {"brand_id": 1, "model_id": 10, "year_id": 2125}]
    get_settings.cache_clear()


def test_formulario_valida_anos(logged_client, db):
    from tests.conftest import csrf_from
    s = Listing(channel="ml", external_id="MLB5", item_id="MLB5", title="X", price_cents=1, status="active",
                synced_at=utcnow())
    db.add(s)
    db.commit()
    page = logged_client.get("/anuncios/massa?ver=1")
    r = logged_client.post("/anuncios/massa/propor", data={
        "csrf_token": csrf_from(page.text), "acao": "compat_veiculo", "anuncio": str(s.id), "marca": "Honda",
        "modelo_moto": "CG 160", "ano_de": "2010", "ano_ate": "2024"}, follow_redirects=True)
    assert "No máximo 10 anos" in r.text
