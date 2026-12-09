"""API do Mercado Livre simulada para os testes (respx)."""

import re

import httpx
import respx

from app.integrations.mercadolivre.auth import TOKEN_URL
from app.integrations.mercadolivre.client import BASE_URL

ME = {"id": 123456, "nickname": "LOJATESTE",
      "seller_reputation": {"level_id": "5_green", "power_seller_status": "gold", "metrics": {
          "sales": {"period": "60 days", "completed": 420},
          "claims": {"period": "60 days", "rate": 0.0175, "value": 7},
          "delayed_handling_time": {"period": "60 days", "rate": 0.03, "value": 12},
          "cancellations": {"period": "60 days", "rate": 0.002, "value": 1}}}}

def _recent(hours_ago: float) -> str:
    """Data no formato do Mercado Livre, relativa a agora (o teste não "envelhece" com o calendário)."""
    from datetime import datetime, timedelta, timezone
    moment = datetime.now(timezone(timedelta(hours=-3))) - timedelta(hours=hours_ago)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.000-03:00")


QUESTIONS = [
    {"id": 9001, "item_id": "MLB1", "status": "UNANSWERED", "text": "Serve para bebida gelada?",
     "date_created": _recent(2), "answer": None},
    {"id": 9002, "item_id": "MLB2", "status": "ANSWERED", "text": "Tem garantia?",
     "date_created": _recent(3),
     "answer": {"text": "Sim, 90 dias.", "date_created": _recent(2.9)}},
    {"id": 9003, "item_id": "MLB1", "status": "BANNED", "text": "",
     "date_created": _recent(4)},
    {"id": 8000, "item_id": "MLB1", "status": "ANSWERED", "text": "Pergunta muito antiga",
     "date_created": "2020-01-01T08:00:00.000-03:00", "answer": {"text": "ok"}},
]

ITEMS = {"MLB1": "Caneca Térmica 500ml", "MLB2": "Garrafa Térmica 1L"}

# Anúncios completos (lista de anúncios da loja): um simples e um com variações.
FULL_ITEMS = {
    "MLB1": {"id": "MLB1", "title": "Caneca Térmica 500ml", "price": 69.9, "available_quantity": 7,
             "status": "active", "permalink": "https://produto.mercadolivre.com.br/MLB1",
             "attributes": [{"id": "SELLER_SKU", "value_name": "CAN-01"}], "shipping": {"logistic_type": "xd_drop_off"}},
    "MLB2": {"id": "MLB2", "title": "Garrafa Térmica 1L", "price": 99.9, "available_quantity": 50,
             "status": "active", "attributes": [], "shipping": {"logistic_type": "fulfillment"},
             "variations": [
                 {"id": 11, "available_quantity": 30, "attribute_combinations": [{"value_name": "Preta"}],
                  "attributes": [{"id": "SELLER_SKU", "value_name": "GAR-01"}]},
                 {"id": 12, "available_quantity": 20, "attribute_combinations": [{"value_name": "Azul"}],
                  "attributes": [{"id": "SELLER_SKU", "value_name": "GAR-02"}]}]},
}

ORDERS = [
    # pedido simples: taxa 2 × 10,49
    {"id": 2000001, "pack_id": None, "order_items": [{"quantity": 2, "sale_fee": 10.49}],
     "status": "paid", "shipping": {"id": 4100001}, "date_created": "2026-11-06T13:42:00.000-03:00",
     "payments": [{"id": 8000001, "status": "approved", "total_paid_amount": 94.9,
                   "date_approved": "2026-11-10T17:59:15.000-04:00"}]},
    # pacote com dois pedidos: no Olist vira um pedido só (número do pacote)
    {"id": 2000002, "pack_id": 3000001, "order_items": [{"quantity": 1, "sale_fee": 5.0}],
     "status": "paid", "shipping": {"id": 4100002}},
    {"id": 2000003, "pack_id": 3000001, "order_items": [{"quantity": 1, "sale_fee": 7.5}]},
]


def _questions(request):
    status = request.url.params.get("status")
    data = [q for q in QUESTIONS if not status or q["status"] == status]
    return httpx.Response(200, json={"total": len(data), "limit": 50, "questions": data})


def _items(request):
    ids = request.url.params["ids"].split(",")
    return httpx.Response(200, json=[{"code": 200, "body": FULL_ITEMS.get(i, {"id": i, "title": ITEMS.get(i, "?")})}
                                     for i in ids])


# Envios: um pronto para enviar (prazo vem do SLA), um do Full, um já enviado.
SHIPMENTS = {
    "4100001": {"id": 4100001, "status": "ready_to_ship", "substatus": "ready_to_print", "logistic_type": "xd_drop_off"},
    "4100002": {"id": 4100002, "status": "ready_to_ship", "logistic_type": "fulfillment"},
}
SLA = {"4100001": {"status": "on_time", "expected_date": "2026-11-10T15:00:00.000-03:00"}}


# Pós-venda: uma conversa com pergunta do comprador e uma reclamação aberta.
AGENT_ID = 3037675074  # na nova mensageria, as mensagens do comprador chegam "de" um agente do ML
UNREAD = {"user_id": 123456, "results": [{"resource": "/packs/3000001/sellers/123456", "count": 1}]}
PACK_MESSAGES = {
    "3000001": {
        "paging": {"limit": 20, "offset": 0, "total": 2},
        "conversation_status": {"status": "active", "substatus": None, "claim_id": None},
        "messages": [
            {"id": "m1", "from": {"user_id": 123456}, "to": {"user_id": AGENT_ID}, "status": "available",
             "text": "Olá! Obrigado pela compra.", "message_date": {"created": "2026-11-09T12:00:00.000Z"}},
            {"id": "m2", "from": {"user_id": AGENT_ID}, "to": {"user_id": 123456}, "status": "available",
             "text": "Quando chega meu pedido?", "message_date": {"created": "2026-11-10T13:00:00.000Z"}},
        ],
        "seller_max_message_length": 350,
    },
}
CLAIMS = [{
    "id": 5300001, "resource_id": 2000001, "status": "opened", "type": "mediations", "stage": "claim",
    "resource": "order", "reason_id": "PNR9501", "date_created": "2026-11-09T10:00:00.000-03:00",
    "last_updated": "2026-11-10T09:00:00.000-03:00",
    "players": [{"role": "complainant", "type": "buyer", "user_id": 99, "available_actions": []},
                {"role": "respondent", "type": "seller", "user_id": 123456, "available_actions": [
                    {"action": "send_message_to_complainant", "mandatory": True,
                     "due_date": "2026-11-12T10:00:00.000-03:00"}]}],
}]
CLAIM_DETAIL = {"due_date": "2026-11-12T10:00:00.000-03:00", "action_responsible": "seller",
                "title": "Responda o comprador", "description": "Você tem até 12/11 para responder.",
                "problem": "O comprador diz que o produto não chegou"}


# Referências de preço (formato real de 11/11/2026). MLB1 tem SKU CAN-01 nos anúncios falsos.
PRICE_ITEMS = {"total": 1, "items": ["MLB1"]}
PRICE_DETAILS = {
    "MLB1": {"item_id": "MLB1", "status": "with_benchmark_highest", "current_price": {"amount": 69.9},
             "suggested_price": {"amount": 61.62}, "lowest_price": {"amount": 61.62},
             "internal_price": {"amount": 61.62}, "costs": {"selling_fees": 7.39, "shipping_fees": 9.15},
             "applicable_suggestion": True, "percent_difference": 9, "metadata": {"compared_values": 5}},
}

# Avaliações (formato da documentação de 11/11/2026).
REVIEWS = {
    "MLB1": {"paging": {"total": 20, "limit": 50, "offset": 0}, "rating_average": 4.1,
             "rating_levels": {"one_star": 2, "two_star": 1, "three_star": 1, "four_star": 4, "five_star": 12},
             "reviews": [
                 {"id": 9001, "date_created": "2026-11-01T10:00:00Z", "status": "published", "rate": 2,
                  "title": "Tampa ruim", "content": "A tampa vaza água.", "attributes_variation": []},
                 {"id": 9002, "date_created": "2026-11-02T10:00:00Z", "status": "published", "rate": 5,
                  "title": "Ótima", "content": "Gostei muito."},
             ]},
}
PERFORMANCE = {
    "MLB1": {"entity_id": "MLB1", "score": 48, "level": "Bad", "level_wording": "Básica", "buckets": [
        {"key": "PICTURES", "title": "Fotos", "status": "PENDING", "variables": [
            {"key": "PICTURES_QTY", "status": "PENDING", "title": "Mostre o produto com mais fotos", "rules": [
                {"key": "MIN_PICTURES", "status": "PENDING", "wordings": {
                    "label": "Adicionar fotos", "title": "Use pelo menos 5 fotos.",
                    "link": "https://www.mercadolivre.com.br/syi/core/modify?itemId=MLB1"}}]}]},
        {"key": "CHARACTERISTICS", "title": "Ficha técnica", "status": "COMPLETED", "variables": []}]},
}
CLAIM_REASON = {"id": "PDD9549", "name": "defective_product", "detail": "O produto veio com defeito"}

# Mercado Pago: data de liberação e valor líquido (formato confirmado com dados reais em 11/11/2026).
MP_PAYMENTS = {
    "8000001": {"status": "approved", "money_release_date": "2026-12-08T17:59:16.000-04:00",
                "money_release_status": "pending", "transaction_amount": 94.9,
                "transaction_details": {"net_received_amount": 68.76}},
}


VISITS: dict[str, int] = {}  # visitas acumuladas por anúncio
VISITS_30: dict[str, int] = {}  # visitas dos últimos 30 dias


def install(router: respx.Router) -> dict[str, respx.Route]:
    return {
        "token": router.post(TOKEN_URL).mock(return_value=httpx.Response(200, json={
            "access_token": "APP_USR-novo", "token_type": "Bearer", "expires_in": 21600,
            "scope": "offline_access read write", "user_id": 123456, "refresh_token": "TG-novo"})),
        "me": router.get(f"{BASE_URL}/users/me").mock(return_value=httpx.Response(200, json=ME)),
        # Mercado Ads: por padrão a loja não tem Product Ads (404 "No permissions found").
        "ads_advertisers": router.get(f"{BASE_URL}/advertising/advertisers").mock(
            return_value=httpx.Response(404, json={"message": "No permissions found for user_id"})),
        "questions": router.get(f"{BASE_URL}/questions/search").mock(side_effect=_questions),
        "items": router.get(f"{BASE_URL}/items").mock(side_effect=_items),
        "my_items": router.get(url__regex=re.escape(BASE_URL) + r"/users/\d+/items/search").mock(
            side_effect=lambda r: httpx.Response(200, json={"results": [], "paging": {"total": 0}})
            if r.url.params.get("tags") else
            httpx.Response(200, json={"results": list(FULL_ITEMS), "paging": {"total": len(FULL_ITEMS)}})),
        # Compatibilidade de autopeças: por padrão, nenhum veículo.
        "compat": router.get(url__regex=re.escape(BASE_URL) + r"/items/[A-Z0-9]+/compatibilities$").mock(
            return_value=httpx.Response(200, json={"products": []})),
        "shipment": router.get(url__regex=re.escape(BASE_URL) + r"/shipments/(?P<sid>\d+)$").mock(
            side_effect=lambda r, sid: httpx.Response(200, json=SHIPMENTS.get(sid, {"status": "shipped"}))),
        "sla": router.get(url__regex=re.escape(BASE_URL) + r"/shipments/(?P<sid>\d+)/sla$").mock(
            side_effect=lambda r, sid: httpx.Response(200, json=SLA.get(sid, {}))),
        "unread": router.get(f"{BASE_URL}/messages/unread").mock(return_value=httpx.Response(200, json=UNREAD)),
        "pack_messages": router.get(url__regex=re.escape(BASE_URL) + r"/messages/packs/(?P<pack>\d+)/sellers/\d+").mock(
            side_effect=lambda r, pack: httpx.Response(200, json=PACK_MESSAGES.get(pack, {"messages": []}))),
        "claims": router.get(f"{BASE_URL}/post-purchase/v1/claims/search").mock(return_value=httpx.Response(
            200, json={"paging": {"total": len(CLAIMS), "offset": 0, "limit": 30}, "data": CLAIMS})),
        "claim_detail": router.get(url__regex=re.escape(BASE_URL) + r"/post-purchase/v1/claims/\d+/detail$").mock(
            return_value=httpx.Response(200, json=CLAIM_DETAIL)),
        "claim_reputation": router.get(
            url__regex=re.escape(BASE_URL) + r"/post-purchase/v1/claims/\d+/affects-reputation$").mock(
            return_value=httpx.Response(200, json={"affects_reputation": "affected", "has_incentive": True})),
        "mp_payment": router.get(url__regex=r"https://api\.mercadopago\.com/v1/payments/(?P<pid>\d+)$").mock(
            side_effect=lambda r, pid: httpx.Response(200, json=MP_PAYMENTS.get(pid, {"status": "approved"}))),
        "price_items": router.get(url__regex=re.escape(BASE_URL) + r"/suggestions/user/\d+/items$").mock(
            return_value=httpx.Response(200, json=PRICE_ITEMS)),
        "price_detail": router.get(url__regex=re.escape(BASE_URL) + r"/suggestions/items/(?P<iid>\w+)/details$").mock(
            side_effect=lambda r, iid: httpx.Response(200, json=PRICE_DETAILS.get(iid, {}))),
        "price_automation": router.get(url__regex=re.escape(BASE_URL) + r"/pricing-automation/users/\d+/items").mock(
            return_value=httpx.Response(200, json={"items": [], "paging": {"total": 0}})),
        "reviews": router.get(url__regex=re.escape(BASE_URL) + r"/reviews/item/(?P<iid>\w+)(\?.*)?$").mock(
            side_effect=lambda r, iid: httpx.Response(200, json=REVIEWS.get(iid, {"reviews": []}))),
        "claim_reason": router.get(url__regex=re.escape(BASE_URL) + r"/post-purchase/v1/claims/reasons/\w+$").mock(
            return_value=httpx.Response(200, json=CLAIM_REASON)),
        "item": router.get(url__regex=re.escape(BASE_URL) + r"/items/(?P<iid>MLB\w+)$").mock(
            side_effect=lambda r, iid: httpx.Response(200, json=FULL_ITEMS.get(iid, {"id": iid, "title": ITEMS.get(iid, iid)}))),
        "performance": router.get(url__regex=re.escape(BASE_URL) + r"/item/(?P<iid>\w+)/performance$").mock(
            side_effect=lambda r, iid: httpx.Response(200, json=PERFORMANCE.get(iid, {"score": 90}))),
        # Promoções: por padrão, nenhuma campanha.
        "trends": router.get(url__regex=re.escape(BASE_URL) + r"/trends/MLB(/\w+)?$").mock(
            return_value=httpx.Response(200, json=[{"keyword": "retrovisor cg", "url": "u"}])),
        "promotions": router.get(url__regex=re.escape(BASE_URL) + r"/seller-promotions/users/\d+").mock(
            return_value=httpx.Response(200, json={"results": [], "paging": {"offset": 0, "limit": 50, "total": 0}})),
        # Visitas: acumulado de 2 anos (1 anúncio por chamada) e últimos N dias.
        "visits_total": router.get(f"{BASE_URL}/visits/items").mock(
            side_effect=lambda r: httpx.Response(200, json={r.url.params["ids"]: VISITS.get(r.url.params["ids"], 0)})),
        "visits_window": router.get(url__regex=re.escape(BASE_URL) + r"/items/(?P<iid>\w+)/visits/time_window").mock(
            side_effect=lambda r, iid: httpx.Response(200, json={"item_id": iid, "total_visits": VISITS_30.get(iid, 0),
                                                                 "last": 30, "unit": "day", "results": []})),
        # Custos por anúncio: tarifa de 12% e frete de R$ 20,00 pagos pela loja.
        "listing_prices": router.get(f"{BASE_URL}/sites/MLB/listing_prices").mock(return_value=httpx.Response(
            200, json=[{"listing_type_id": "gold_special", "sale_fee_amount": 8.39,
                        "sale_fee_details": {"percentage_fee": 12, "fixed_fee": 0}}])),
        "free_shipping": router.get(url__regex=re.escape(BASE_URL) + r"/users/\d+/shipping_options/free").mock(
            return_value=httpx.Response(200, json={"coverage": {"all_country": {"list_cost": 20.0, "currency_id": "BRL"}}})),
        "orders": router.get(f"{BASE_URL}/orders/search").mock(return_value=httpx.Response(200, json={
            "results": ORDERS, "paging": {"total": len(ORDERS), "offset": 0, "limit": 50}})),
    }
