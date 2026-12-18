"""Shopee → painel: pedidos (situação e prazo de envio), taxas e valor líquido. API simulada."""

from datetime import datetime, timedelta, timezone

import httpx
import pytest
import respx
from sqlalchemy import select

from app.core.db import get_sessionmaker, utcnow
from app.integrations.shopee.client import ShopeeClient, to_timestamp
from app.integrations.shopee.mapping import income_from, shipment_from
from app.integrations.tokens import TokenSet, store_tokens
from app.models import IntegrationAccount, MarketplaceFee, Order, Shipment, SyncRun
from app.models.enums import Channel, KanbanStatus, Provider, SyncStatus
from app.services import dashboard
from app.sync.shopee_sync import run_shopee_sync
from tests.test_shopee_auth import shopee_env  # noqa: F401 - fixture
from tests.test_shopee_client import FakeTokens

HOST = "https://partner.shopeemobile.com/api/v2"
DEADLINE = datetime(2026, 11, 27, 18, 0)

ESCROW = {"order_sn": "SN1", "order_income": {
    "escrow_amount": 78.4, "commission_fee": 14.0, "net_commission_fee": 12.0, "service_fee": 6.0,
    "net_service_fee": 5.0, "seller_transaction_fee": 1.5, "seller_order_processing_fee": 3.0,
    "order_ams_commission_fee": 0.1, "final_shipping_fee": -4.0, "buyer_total_amount": 100.0}}


def _detail(sn, status, **extra):
    return {"order_sn": sn, "order_status": status, "ship_by_date": to_timestamp(DEADLINE),
            "package_list": [{"package_number": f"PK{sn}"}], **extra}


def _shopee_api(router, details, escrow=ESCROW, comments=None, ads=None, items=None, documents=None, returns=None):
    def ok(body):
        return httpx.Response(200, json={"error": "", "message": "", **body})
    router.get(f"{HOST}/shop/get_shop_info").mock(return_value=ok(
        {"shop_name": "Atacadão Motopeças", "status": "NORMAL", "expire_time": 1795800000}))
    router.get(f"{HOST}/order/get_order_list").mock(return_value=ok({"response": {
        "more": False, "next_cursor": "", "order_list": [{"order_sn": d["order_sn"]} for d in details]}}))
    detail_route = router.get(f"{HOST}/order/get_order_detail").mock(
        return_value=ok({"response": {"order_list": details}}))
    escrow_route = router.get(f"{HOST}/payment/get_escrow_detail").mock(
        side_effect=lambda r: ok({"response": {**escrow, "order_sn": r.url.params["order_sn"]}}))
    router.get(f"{HOST}/account_health/get_shop_performance").mock(return_value=ok({"response": PERFORMANCE}))
    router.get(f"{HOST}/ads/get_all_cpc_ads_daily_performance").mock(return_value=ok({"response": ads or []}))
    router.get(f"{HOST}/product/get_item_list").mock(return_value=ok({"response": {
        "item": [{"item_id": int(i["item_id"]), "item_status": i.get("item_status", "NORMAL")} for i in items or []],
        "total_count": len(items or []), "has_next_page": False}}))
    router.get(f"{HOST}/product/get_item_base_info").mock(return_value=ok({"response": {"item_list": items or []}}))
    if not any("get_model_list" in str(r.pattern) for r in router.routes):
        router.get(f"{HOST}/product/get_model_list").mock(return_value=ok({"response": {"model": []}}))
    router.get(f"{HOST}/product/get_comment").mock(return_value=ok({"response": {
        "item_comment_list": comments or [], "more": False, "next_cursor": ""}}))
    router.get(f"{HOST}/product/get_item_extra_info").mock(return_value=ok({"response": {"item_list": [
        {"item_id": int(i["item_id"]), "views": int(i.get("views", 0)), "sale": 0} for i in items or []]}}))
    router.get(f"{HOST}/returns/get_return_list").mock(return_value=ok({"response": {
        "more": False, "return": returns or []}}))

    def doc_result(request):  # documento de envio: READY se informado; senão "crie o documento primeiro"
        import json as _json
        rows = []
        for o in _json.loads(request.content)["order_list"]:
            # o documento é por tipo: sem o tipo sugerido, a consulta não acha o que foi gerado no Seller Centre
            st = (documents or {}).get(o["order_sn"]) if o.get("shipping_document_type") == "THERMAL_AIR_WAYBILL" else None
            rows.append({"order_sn": o["order_sn"], "status": st} if st else
                        {"order_sn": o["order_sn"], "fail_error": "logistics.shipping_document_should_print_first",
                         "fail_message": "The package can not print now, please create shipping document first."})
        return ok({"response": {"result_list": rows}})
    router.post(f"{HOST}/logistics/get_shipping_document_result").mock(side_effect=doc_result)

    def doc_param(request):  # tipo de documento sugerido pela Shopee
        import json as _json
        return ok({"response": {"result_list": [
            {"order_sn": o["order_sn"], "suggest_shipping_document_type": "THERMAL_AIR_WAYBILL"}
            for o in _json.loads(request.content)["order_list"]]}})
    router.post(f"{HOST}/logistics/get_shipping_document_parameter").mock(side_effect=doc_param)
    return detail_route, escrow_route


# Trecho do exemplo da documentação oficial (v2.account_health.get_shop_performance).
PERFORMANCE = {
    "overall_performance": {"custom_service_failed": 1, "fulfillment_failed": 0, "listing_failed": 0, "rating": 3},
    "metric_list": [
        {"current_period": 4.8, "last_period": 4.7, "metric_id": 22, "metric_name": "shop_rating", "metric_type": 3,
         "parent_metric_id": 0, "target": {"comparator": ">=", "value": 4.5}, "unit": 1},
        {"current_period": 57, "last_period": 57, "metric_id": 11, "metric_name": "response_rate", "metric_type": 3,
         "parent_metric_id": 0, "target": {"comparator": ">=", "value": 70}, "unit": 2},
        {"current_period": None, "last_period": None, "metric_id": 1, "metric_name": "late_shipment_rate",
         "metric_type": 1, "parent_metric_id": 0, "target": {"comparator": "<", "value": 10}, "unit": 2},
    ],
}


@pytest.fixture
def shopee_account(db, shopee_env):  # noqa: F811
    account = IntegrationAccount(provider=Provider.SHOPEE, account_name="Shopee", external_id="54804", extra={})
    store_tokens(account, TokenSet(access_token="a", refresh_token="r", expires_in=14400))
    db.add(account)
    db.commit()
    return account


def _factory(shop):
    return ShopeeClient(FakeTokens(), shop, sleep=lambda _s: None)


def test_traducao_da_situacao_e_das_taxas():
    s = shipment_from(_detail("A", "PROCESSED"))
    assert (s.status, s.substatus, s.shipment_id, s.dispatch_deadline) == ("ready_to_ship", "arranged", "PKA", DEADLINE)
    assert shipment_from(_detail("B", "COMPLETED", pickup_done_time=to_timestamp(DEADLINE))).shipped_at == DEADLINE
    assert shipment_from(_detail("C", "READY_TO_SHIP", fulfillment_flag="fulfilled_by_shopee")).logistic_type \
        == "fulfillment"
    income = income_from(ESCROW)
    # taxa = comissão líquida 12 + serviço líquido 5 + transação 1,50 + por pedido 3 + afiliados 0,10
    assert (income.fee_cents, income.net_cents, income.seller_shipping_cents) == (2160, 7840, 400)
    assert income_from({}).fee_cents == 0 and income_from({}).net_cents is None


@respx.mock
def test_sincronizacao_le_envios_e_taxas_e_liga_ao_pedido_do_olist(db, shopee_account):
    db.add(Order(channel=Channel.SHOPEE, external_id="SN1", customer_short_name="Ana S.",
                 items_total_cents=10000, ordered_at=datetime(2026, 11, 26, 12, 0)))
    db.commit()
    details = [_detail("SN1", "READY_TO_SHIP"), _detail("SN2", "UNPAID"), _detail("SN3", "CANCELLED")]
    detail_route, escrow_route = _shopee_api(respx, details)
    run = run_shopee_sync(get_sessionmaker(), client_factory=_factory)
    assert run.status == SyncStatus.OK, run.error
    assert run.counts == {"pedidos": 3, "envios": 3, "taxas": 1, "avaliacoes": 0, "publicidade": 0, "anuncios": 0,
                          "documentos": 0, "devolucoes": 0, "visitas": 0}
    # só os campos necessários: nada de endereço/telefone do comprador
    fields = detail_route.calls[0].request.url.params["response_optional_fields"]
    assert "recipient_address" not in fields and "buyer_username" not in fields
    # taxa só de pedido pago e não cancelado
    assert [c.request.url.params["order_sn"] for c in escrow_route.calls] == ["SN1"]
    db.expire_all()
    order = db.scalar(select(Order).where(Order.external_id == "SN1"))
    assert (order.marketplace_fee_cents, order.fees_known, order.net_received_cents) == (2160, True, 7840)
    ship = db.scalar(select(Shipment).where(Shipment.order_ref == "SN1"))
    assert (ship.channel, ship.status, ship.dispatch_deadline) == (Channel.SHOPEE, "ready_to_ship", DEADLINE)
    account = db.get(IntegrationAccount, shopee_account.id)
    assert account.account_name == "Atacadão Motopeças" and account.extra["shop_status"] == "NORMAL"
    # 2ª rodada: começa do cursor (com folga), não 15 dias atrás
    run_shopee_sync(get_sessionmaker(), client_factory=_factory)
    first, second = [c.request.url.params for c in respx.calls if "get_order_list" in str(c.request.url)][:2]
    assert int(second["time_from"]) > int(first["time_from"])
    assert all(c.request.method == "GET" for c in respx.calls)


@respx.mock
def test_taxa_lida_antes_do_pedido_chegar_no_olist_e_ligada_depois(db, shopee_account):
    _shopee_api(respx, [_detail("SN9", "SHIPPED")])
    run_shopee_sync(get_sessionmaker(), client_factory=_factory)
    fee = db.scalar(select(MarketplaceFee).where(MarketplaceFee.order_ref == "SN9"))
    assert (fee.channel, fee.fee_cents, fee.net_cents) == (Channel.SHOPEE, 2160, 7840)


@respx.mock
def test_quadro_envios_de_hoje_mostra_a_shopee(db, shopee_account, monkeypatch):
    from app.core import timeutil
    db.add(Order(channel=Channel.SHOPEE, external_id="SN1", customer_short_name="Ana S.",
                 items_total_cents=10000, ordered_at=datetime(2026, 11, 26, 12, 0),
                 kanban_status=KanbanStatus.TO_PICK))
    db.commit()
    monkeypatch.setattr(dashboard, "local_today", lambda: DEADLINE.date())
    monkeypatch.setattr(dashboard, "utcnow", lambda: datetime(2026, 11, 27, 12, 0))
    from app.sync import shopee_sync as ss
    monkeypatch.setattr(ss, "utcnow", lambda: datetime(2026, 11, 27, 12, 0))
    # Envio organizado, documento ainda não gerado ("Em aberto" no Gerar documento) → Em aberto
    _shopee_api(respx, [_detail("SN1", "PROCESSED")])
    run_shopee_sync(get_sessionmaker(), client_factory=_factory)
    columns = {c.status: c for c in dashboard._shipment_cards(db, Channel.SHOPEE)[0]}
    assert [c.external_id for c in columns[KanbanStatus.TO_PICK].orders] == ["SN1"]
    assert columns[KanbanStatus.TO_PICK].orders[0].label_ready  # a etiqueta já pode sair pelo painel
    # Documento gerado ("Concluído") → Embalado; e continua assim ao reler o pedido
    respx.reset()
    _shopee_api(respx, [_detail("SN1", "PROCESSED")], documents={"SN1": "READY"})
    run_shopee_sync(get_sessionmaker(), client_factory=_factory)
    db.expire_all()
    columns = {c.status: c for c in dashboard._shipment_cards(db, Channel.SHOPEE)[0]}
    cards = columns[KanbanStatus.PACKED].orders
    assert [c.external_id for c in cards] == ["SN1"] and cards[0].channel == Channel.SHOPEE
    assert dashboard._shipment_cards(db, Channel.ML)[0][0].orders == []


@respx.mock
def test_erro_de_acesso_vira_alerta_sem_derrubar(db, shopee_account):
    respx.get(f"{HOST}/shop/get_shop_info").mock(
        return_value=httpx.Response(403, json={"error": "error_auth", "message": "Invalid access_token."}))
    run = run_shopee_sync(get_sessionmaker(), client_factory=_factory)
    assert run.status == SyncStatus.ERROR and "Conectar de novo" in run.error


def test_sem_conta_nao_faz_nada(db):
    assert run_shopee_sync(get_sessionmaker()) is None
    assert db.scalar(select(SyncRun)) is None


@respx.mock
def test_saude_da_loja_aparece_na_reputacao(db, shopee_account, logged_client):
    _shopee_api(respx, [])
    run = run_shopee_sync(get_sessionmaker(), client_factory=_factory)
    assert run.status == SyncStatus.OK, run.error
    db.expire_all()
    extra = db.get(IntegrationAccount, shopee_account.id).extra
    assert (extra["rating"], extra["performance_level"], extra["performance_label"]) == (4.8, 3, "Boa")
    assert extra["performance_failed"] == 1 and extra["performance_metrics"]["11"]["atual"] == 57
    html = logged_client.get("/reputacao").text  # o card de reputação saiu da Visão geral (04/12/2026)
    assert "Shopee" in html and "4,8 ★" in html and ">Boa<" in html
    # de hora em hora: a segunda leitura logo depois não consulta de novo
    calls = len([c for c in respx.calls if "get_shop_performance" in str(c.request.url)])
    run_shopee_sync(get_sessionmaker(), client_factory=_factory)
    assert len([c for c in respx.calls if "get_shop_performance" in str(c.request.url)]) == calls


@respx.mock
def test_avaliacoes_da_shopee_entram_na_qualidade(db, shopee_account):
    from app.models import ItemRating, Order, OrderItem, Product, ProductReview
    from app.services.quality import product_quality
    p = Product(sku="CAPA-1", name="Capa de chuva", cost_cents=1000)
    db.add(p)
    db.flush()
    o = Order(channel="shopee", external_id="SNX", customer_short_name="A", items_total_cents=5000,
              ordered_at=utcnow() - timedelta(days=3), kanban_status="enviado")
    o.items.append(OrderItem(product_id=p.id, sku="CAPA-1", title="Capa", quantity=1, unit_price_cents=5000))
    db.add(o)
    db.commit()
    now = int(utcnow().replace(tzinfo=timezone.utc).timestamp())
    comments = [
        {"comment_id": 1, "comment": "Veio rasgada", "buyer_username": "fulano", "order_sn": "SNX", "item_id": 777,
         "rating_star": 2, "create_time": now - 3600, "hidden": False},
        {"comment_id": 2, "comment": "Ótima", "buyer_username": "beltrano", "order_sn": "OUTRO", "item_id": 777,
         "rating_star": 5, "create_time": now - 7200, "hidden": False},
    ]
    _shopee_api(respx, [], comments=comments)
    run = run_shopee_sync(get_sessionmaker(), client_factory=_factory)
    assert run.status == SyncStatus.OK and run.counts["avaliacoes"] == 2, run.error
    rating = db.scalar(select(ItemRating).where(ItemRating.channel == "shopee"))
    assert (rating.item_id, rating.product_id, rating.average, rating.total, rating.low) == ("777", p.id, 3.5, 2, 1)
    review = db.scalar(select(ProductReview).where(ProductReview.channel == "shopee"))
    assert (review.rate, review.content, review.product_id) == (2, "Veio rasgada", p.id)
    assert "fulano" not in str(review.__dict__)  # o nome do comprador não é guardado
    q = {x.product.sku: x for x in product_quality(db)}["CAPA-1"]
    assert q.low_reviews and q.rating_average == 3.5


@respx.mock
def test_shopee_ads_entra_na_publicidade_e_no_lucro_da_venda(db, shopee_account, logged_client):
    from app.core.timeutil import local_day_bounds_utc, local_today
    from app.models import AdDaily, Order
    from app.services.ads import shopee_ads_summary
    from app.services.dashboard import order_margin
    from app.services.dre import month_dre
    today = local_today()
    noon = local_day_bounds_utc(today)[0] + timedelta(hours=15)
    a = Order(channel="shopee", external_id="SA", customer_short_name="A", items_total_cents=10000, ordered_at=noon,
              kanban_status="enviado", net_received_cents=8000)
    b = Order(channel="shopee", external_id="SB", customer_short_name="B", items_total_cents=30000, ordered_at=noon,
              kanban_status="enviado", net_received_cents=24000)
    db.add_all([a, b])
    db.commit()
    ads = [{"date": today.strftime("%d-%m-%Y"), "expense": 20.0, "broad_gmv": 120.0, "direct_gmv": 100.0,
            "clicks": 50, "impression": 900, "broad_order": 2, "broad_item_sold": 3}]
    route = _shopee_api(respx, [], ads=ads)
    run = run_shopee_sync(get_sessionmaker(), client_factory=_factory)
    assert run.status == SyncStatus.OK and run.counts["publicidade"] == 1, run.error
    call = [c for c in respx.calls if "get_all_cpc_ads_daily_performance" in str(c.request.url)][0]
    assert call.request.url.params["end_date"] == today.strftime("%d-%m-%Y")
    row = db.scalar(select(AdDaily).where(AdDaily.channel == "shopee"))
    assert (row.cost_cents, row.revenue_cents, row.clicks, row.sales) == (2000, 12000, 50, 2)
    db.expire_all()
    a, b = db.get(Order, a.id), db.get(Order, b.id)
    assert (a.ads_cost_cents, b.ads_cost_cents) == (500, 1500)  # 20 reais divididos pelo valor
    assert order_margin(a, 0).ads_cents == 500
    s = shopee_ads_summary(db, 7)
    assert s.cost == 2000 and round(s.roas, 1) == 6.0 and s.shopee_revenue == 40000
    assert month_dre(db, today).ads >= 2000
    html = logged_client.get("/publicidade").text
    assert "Shopee (Shopee Ads)" in html and "R$ 20,00" in html
    del route


@respx.mock
def test_anuncios_da_shopee_com_preco_estoque_e_compatibilidade(db, shopee_account):
    from app.models import Listing, ListingCompat, Product
    p = Product(sku="CAPA-1", name="Capa", cost_cents=100)
    db.add(p)
    db.commit()
    items = [{"item_id": 777, "item_name": "Capa de chuva", "item_sku": "CAPA-1", "item_status": "NORMAL",
              "price_info": [{"current_price": 89.9, "original_price": 99.9}],
              "stock_info_v2": {"summary_info": {"total_available_stock": 12, "total_reserved_stock": 2},
                                "seller_stock": [{"location_id": "BRZ", "stock": 4, "if_saleable": True}],
                                "shopee_stock": [{"location_id": "SP1", "stock": 5}, {"location_id": "SP2", "stock": 3}]},
              "compatibility_info": {"vehicle_info_list": [{"brand_id": 1, "model_id": 2}, {"brand_id": 1}]}},
             {"item_id": 888, "item_name": "Retrovisor", "item_sku": "", "item_status": "UNLIST", "has_model": True}]
    _shopee_api(respx, [], items=items)
    run = run_shopee_sync(get_sessionmaker(), client_factory=_factory)
    assert run.status == SyncStatus.OK and run.counts["anuncios"] == 2, run.error
    rows = {r.item_id: r for r in db.scalars(select(Listing).where(Listing.channel == "shopee"))}
    assert (rows["777"].product_id, rows["777"].price_cents, rows["777"].available_quantity, rows["777"].status) == \
        (p.id, 9990, 12, "active")  # preço do anúncio = original_price (não o com desconto da promoção)
    assert rows["888"].status == "paused" and rows["888"].product_id is None
    # Estoque por lugar (stock_info_v2): armazém da Shopee (Full), com a loja e reservado.
    assert (rows["777"].full_quantity, rows["777"].seller_quantity, rows["777"].reserved_quantity) == (8, 4, 2)
    info_call = [c for c in respx.calls if "get_item_base_info" in str(c.request.url)][0]
    assert info_call.request.url.params["item_id_list"] == "777,888"
    assert db.scalar(select(ListingCompat).where(ListingCompat.item_id == "777")).total == 2


@respx.mock
def test_variacoes_da_shopee_viram_linhas_com_sku_preco_e_estoque(db, shopee_account):
    from app.models import Listing, Product
    p = Product(sku="CAPA-P", name="Capa P", cost_cents=100)
    db.add(p)
    db.commit()
    items = [{"item_id": 900, "item_name": "Capa de chuva", "item_sku": "", "item_status": "NORMAL", "has_model": True}]
    respx.get(f"{HOST}/product/get_model_list").mock(return_value=httpx.Response(200, json={"error": "", "response": {
        "tier_variation": [{"name": "Tamanho", "option_list": [{"option": "P"}, {"option": "M"}]}],
        "model": [{"model_id": 11, "tier_index": [0], "model_sku": "CAPA-P", "model_status": "MODEL_NORMAL",
                   "price_info": [{"current_price": 59.9}], "stock_info_v2": {"summary_info": {"total_available_stock": 3}}},
                  {"model_id": 12, "tier_index": [1], "model_sku": "CAPA-M", "model_status": "MODEL_UNAVAILABLE",
                   "price_info": [{"current_price": 64.9}], "stock_info_v2": {"summary_info": {"total_available_stock": 0}}}]}}))
    _shopee_api(respx, [], items=items)
    run = run_shopee_sync(get_sessionmaker(), client_factory=_factory)
    assert run.status == SyncStatus.OK, run.error
    rows = {r.external_id: r for r in db.scalars(select(Listing).where(Listing.channel == "shopee"))}
    assert rows["900"].status == "closed"  # a linha do anúncio "inteiro" sai
    p_row, m_row = rows["900-11"], rows["900-12"]
    assert (p_row.variation_label, p_row.product_id, p_row.price_cents, p_row.available_quantity) == ("P", p.id, 5990, 3)
    assert m_row.status == "paused" and m_row.variation_label == "M"


@respx.mock
def test_hora_da_venda_vem_da_shopee_quando_o_olist_manda_so_a_data(db, shopee_account):
    """O Olist às vezes manda só a data ("01/12 00:00"): a hora certa vem do create_time da Shopee."""
    db.add(Order(channel=Channel.SHOPEE, external_id="SN1", customer_short_name="Ana S.",
                 items_total_cents=10000, ordered_at=datetime(2026, 11, 26, 3, 0)))  # 26/11 00:00 em Brasília
    db.commit()
    sold = datetime(2026, 11, 26, 17, 42)  # 14:42 em Brasília
    _shopee_api(respx, [_detail("SN1", "READY_TO_SHIP", create_time=to_timestamp(sold))])
    run_shopee_sync(get_sessionmaker(), client_factory=_factory)
    db.expire_all()
    assert db.scalar(select(Order).where(Order.external_id == "SN1")).ordered_at == sold
    assert db.scalar(select(MarketplaceFee).where(MarketplaceFee.order_ref == "SN1")).sold_at == sold


@respx.mock
def test_devolucoes_da_shopee_sao_lidas(db, shopee_account):
    created = to_timestamp(utcnow() - timedelta(days=3))
    returns = [{"return_sn": "R1", "order_sn": "SN5", "status": "REQUESTED", "reason": "WRONG_ITEM",
                "reassessed_request_reason": "NONE", "text_reason": "Veio outro modelo", "refund_amount": 89.9,
                "create_time": created, "update_time": created, "due_date": created,
                "user": {"username": "comprador", "email": "x@y.com"},
                "item": [{"item_id": 10, "model_id": 0, "name": "Pastilha", "amount": 1, "item_sku": "PAST-1",
                          "variation_sku": ""}]}]
    _shopee_api(respx, [], returns=returns)
    run = run_shopee_sync(get_sessionmaker(), client_factory=_factory)
    assert run.status == SyncStatus.OK and run.counts["devolucoes"] == 1
    from app.models import Claim
    claim = db.scalar(select(Claim).where(Claim.channel == Channel.SHOPEE))
    assert (claim.external_id, claim.order_ref, claim.status, claim.reason_id) == ("R1", "SN5", "requested", "WRONG_ITEM")
    assert claim.refund_cents == 8990 and claim.items[0]["sku"] == "PAST-1" and claim.title == "Veio outro modelo"
    assert "comprador" not in str(claim.items) and "x@y.com" not in (claim.title or "")
    calls = [c for c in respx.calls if "get_return_list" in str(c.request.url)]
    assert len(calls) == 6 and all(c.request.method == "GET" for c in calls)  # 90 dias em fatias de 15
    # Segunda leitura logo depois: não relê (a cada 6 horas).
    run_shopee_sync(get_sessionmaker(), client_factory=_factory)
    assert len([c for c in respx.calls if "get_return_list" in str(c.request.url)]) == 6


def test_shopee_conta_o_que_vence_nas_proximas_24_horas(db, monkeypatch):
    """Shopee: "Dentro das 24h" é o que sai hoje (18/12/2026); o Mercado Livre continua pelo prazo de hoje."""
    from datetime import date
    from app.models import Shipment
    now = datetime(2026, 12, 18, 20, 0)  # 17h em Brasília
    monkeypatch.setattr(dashboard, "utcnow", lambda: now)
    monkeypatch.setattr(dashboard, "local_today", lambda: date(2026, 12, 18))
    for channel, ref, hours, status in [(Channel.SHOPEE, "AMANHA-CEDO", 14, "ready_to_ship"),
                                        (Channel.SHOPEE, "DEPOIS", 40, "ready_to_ship"),
                                        (Channel.SHOPEE, "NAO-PAGO", 14, "pending"),
                                        (Channel.ML, "ML-AMANHA", 14, "ready_to_ship")]:
        db.add(Shipment(channel=channel, shipment_id=ref, order_ref=ref, status=status, checked_at=now,
                        dispatch_deadline=now + timedelta(hours=hours)))
    db.commit()
    columns = {c.status: c for c in dashboard._shipment_cards(db, None)[0]}
    assert [c.external_id for c in columns[KanbanStatus.TO_PICK].orders] == ["AMANHA-CEDO"]
    assert columns[KanbanStatus.TO_PICK].orders[0].time_label == "até 19/12 07:00"


def test_shopee_sem_documento_fica_em_aberto_mesmo_faturado_no_olist(db, monkeypatch):
    """Shopee (18/12/2026): não gerou o documento de envio = Em aberto, mesmo com a nota emitida no Olist."""
    from datetime import date
    now = datetime(2026, 12, 18, 15, 0)
    monkeypatch.setattr(dashboard, "utcnow", lambda: now)
    monkeypatch.setattr(dashboard, "local_today", lambda: date(2026, 12, 18))
    for ref, sub in [("SEM-DOC", "arranged"), ("COM-DOC", "printed"), ("NAO-ORGANIZADO", None)]:
        db.add(Order(channel=Channel.SHOPEE, external_id=ref, customer_short_name="Ana S.", items_total_cents=1000,
                     ordered_at=now, kanban_status=KanbanStatus.PACKED))  # "Faturada" no Olist
        db.add(Shipment(channel=Channel.SHOPEE, shipment_id=ref, order_ref=ref, status="ready_to_ship",
                        substatus=sub, checked_at=now, dispatch_deadline=now + timedelta(hours=10)))
    db.add(Order(channel=Channel.ML, external_id="ML1", customer_short_name="Bia", items_total_cents=1000,
                 ordered_at=now, kanban_status=KanbanStatus.PACKED))
    db.add(Shipment(channel=Channel.ML, shipment_id="ML1", order_ref="ML1", status="ready_to_ship",
                    substatus="ready_for_pickup", checked_at=now, dispatch_deadline=now + timedelta(hours=5)))
    db.commit()
    columns = {c.status: c for c in dashboard._shipment_cards(db, None)[0]}
    assert sorted(c.external_id for c in columns[KanbanStatus.TO_PICK].orders) == ["NAO-ORGANIZADO", "SEM-DOC"]
    assert sorted(c.external_id for c in columns[KanbanStatus.PACKED].orders) == ["COM-DOC", "ML1"]


def test_shopee_documento_que_deixou_de_estar_pronto_volta_para_em_aberto(db):
    """18/12/2026: pedido que esteve "Embalado" e a Shopee responde com outra recusa (não só
    "should_print_first") volta para Em aberto; sem resposta, fica como estava."""
    from app.sync.shopee_sync import _sync_documents
    now = utcnow()
    for ref in ("VOLTOU", "PRONTO", "SEM-RESPOSTA"):
        db.add(Shipment(channel=Channel.SHOPEE, shipment_id=ref, order_ref=ref, status="ready_to_ship",
                        substatus="printed", checked_at=now, dispatch_deadline=now + timedelta(hours=10)))
    db.commit()

    class Labels:
        def document_status(self, orders):
            return {"VOLTOU": "NOT_CREATED", "PRONTO": "READY"}

    _sync_documents(db, Labels())
    rows = {r.order_ref: r.substatus for r in db.scalars(select(Shipment))}
    assert rows == {"VOLTOU": "arranged", "PRONTO": "printed", "SEM-RESPOSTA": "printed"}


def test_shopee_qualquer_recusa_do_documento_e_nao_gerado():
    """get_shipping_document_result: qualquer fail_error = documento não está pronto."""
    from app.integrations.shopee.labels import ShopeeLabels
    labels = ShopeeLabels.__new__(ShopeeLabels)
    replies = iter([{"response": {"result_list": [{"order_sn": "A", "suggest_shipping_document_type": "THERMAL_AIR_WAYBILL"},
                                                  {"order_sn": "B", "suggest_shipping_document_type": "THERMAL_AIR_WAYBILL"}]}},
                    {"response": {"result_list": [{"order_sn": "A", "fail_error": "logistics.package_can_not_print"},
                                                  {"order_sn": "B", "status": "READY"}]}}])
    labels._send = lambda *a, **k: None
    labels._json = lambda _r: next(replies)["response"]
    assert labels.document_status([{"order_sn": "A"}, {"order_sn": "B"}]) == {"A": "NOT_CREATED", "B": "READY"}


def test_mercado_livre_embalado_pela_situacao_do_proprio_ml(db, monkeypatch):
    """Diagnóstico real (18/12/2026): ready_for_pickup = Embalado; ready_to_print e invoice_pending = Em aberto,
    mesmo com a nota "Faturado" no Olist."""
    from datetime import date
    now = datetime(2026, 12, 18, 12, 0)
    monkeypatch.setattr(dashboard, "utcnow", lambda: now)
    monkeypatch.setattr(dashboard, "local_today", lambda: date(2026, 12, 18))
    for ref, sub in [("COLETA", "ready_for_pickup"), ("IMPRIMIR", "ready_to_print"), ("NOTA", "invoice_pending")]:
        db.add(Order(channel=Channel.ML, external_id=ref, customer_short_name="Ana S.", items_total_cents=1000,
                     ordered_at=now, kanban_status=KanbanStatus.PACKED))  # "Faturado" no Olist
        db.add(Shipment(channel=Channel.ML, shipment_id=ref, order_ref=ref, status="ready_to_ship", substatus=sub,
                        logistic_type="cross_docking", checked_at=now, dispatch_deadline=now + timedelta(hours=3)))
    db.commit()
    columns = {c.status: c for c in dashboard._shipment_cards(db, None)[0]}
    assert sorted(c.external_id for c in columns[KanbanStatus.TO_PICK].orders) == ["IMPRIMIR", "NOTA"]
    assert [c.external_id for c in columns[KanbanStatus.PACKED].orders] == ["COLETA"]
