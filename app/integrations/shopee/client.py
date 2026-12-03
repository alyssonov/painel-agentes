"""Cliente da Shopee Open Platform (API v2 oficial) — SOMENTE LEITURA.

Como os outros clientes, herda de ReadOnlyApiClient: só faz GET. Escritas (se
um dia existirem) ficam em módulo separado, usado só pelo ActionGateway.

Documentação oficial consultada em 26/11/2026 (texto copiado do navegador pelo
usuário; o site não abre para leitura automática):
- Autenticação das APIs da loja: https://open.shopee.com/developer-guide/20
  partner_id, timestamp, access_token, shop_id e sign vão na query; sign =
  HMAC-SHA256(partner_key, partner_id + caminho + timestamp + access_token + shop_id).
- GET /api/v2/order/get_order_list
  https://open.shopee.com/documents/v2/v2.order.get_order_list (Order > get_order_list)
  time_range_field (create_time | update_time), time_from/time_to (no máximo 15
  dias), page_size 1–100, cursor/next_cursor, more; resposta em "response";
  erro "order.order_list_invalid_time" se o intervalo passar de 15 dias.

Consultadas em 26/11/2026 (mesmo jeito):
- GET /api/v2/order/get_order_detail
  https://open.shopee.com/documents/v2/v2.order.get_order_detail?module=94&type=1
  order_sn_list com até 50 números separados por vírgula; response_optional_fields
  escolhe os campos extras (pedimos só itens, pacote, datas e total — sem endereço).
- GET /api/v2/payment/get_escrow_detail
  https://open.shopee.com/documents/v2/v2.payment.get_escrow_detail?module=97&type=1
  um order_sn por vez; "order_income" traz escrow_amount e as taxas.
- GET /api/v2/shop/get_shop_info
  https://open.shopee.com/documents/v2/v2.shop.get_shop_info?module=92&type=1
  shop_name, status (NORMAL | BANNED | FROZEN) e expire_time da autorização —
  vêm na raiz da resposta, não dentro de "response".
- GET /api/v2/account_health/get_shop_performance
  https://open.shopee.com/documents/v2/v2.account_health.get_shop_performance
  (consultado em 30/11/2026, texto colado pelo usuário): overall_performance.rating
  (1 Ruim, 2 Precisa melhorar, 3 Bom, 4 Excelente), quantos indicadores estão fora da
  meta por grupo, e metric_list (ex.: metric_id 22 = Shop Rating, 1 = atraso no
  envio, 3 = não cumprimento, 11 = taxa de resposta do chat). Só leitura.
- GET /api/v2/product/get_comment
  https://open.shopee.com/documents/v2/v2.product.get_comment?module=89&type=1
  (consultado em 30/11/2026, texto colado pelo usuário): avaliações da loja, página de
  1 a 100 (page_size) com cursor/next_cursor; a API entrega no máximo 500. Campos:
  comment_id, comment, item_id, order_sn, rating_star, create_time, comment_reply.
- GET /api/v2/ads/get_all_cpc_ads_daily_performance
  https://open.shopee.com/documents/v2/v2.ads.get_all_cpc_ads_daily_performance?module=127&type=1
  (consultado em 30/11/2026, texto colado pelo usuário): Shopee Ads da loja toda, dia a
  dia; start_date/end_date em DD-MM-AAAA, no máximo 1 mês, datas diferentes, até 6 meses
  atrás. "response" é uma LISTA: date, expense, broad_gmv, direct_gmv, clicks,
  impression, broad_order, broad_item_sold...
- GET /api/v2/product/get_item_list e /api/v2/product/get_item_base_info
  https://open.shopee.com/documents/v2/v2.product.get_item_list?module=89&type=1
  https://open.shopee.com/documents/v2/v2.product.get_item_base_info?module=89&type=1
  (consultados em 30/11/2026, texto colado pelo usuário): lista de anúncios (offset,
  page_size até 100, item_status repetido na URL) e detalhes de até 50 por vez
  (item_name, item_sku, item_status, price_info, stock_info_v2, has_model e
  compatibility_info.vehicle_info_list com brand/model/year/version_id).
- GET /api/v2/product/get_model_list (item_id)
  https://open.shopee.com/documents/v2/v2.product.get_boosted_list?module=89&type=1
  (consultado em 03/12/2026, texto colado pelo usuário): item_list [{item_id, cool_down_second}].
  https://open.shopee.com/documents/v2/v2.product.get_model_list?module=89&type=1
  (consultado em 30/11/2026): variações (model_id, model_sku, model_status, price_info,
  stock_info_v2, tier_index) e os nomes das opções (tier_variation[].option_list[].option).
- GET /api/v2/product/get_vehicle_list_by_compatibility_detail
  https://open.shopee.com/documents/v2/v2.product.get_vehicle_list_by_compatibility_detail?module=89&type=1
  (consultado em 30/11/2026): compatibility_details = Brand | Model | Year | Version, com
  brand_id/model_id/year_id; language=pt-br; devolve vehicle_list com ids e nomes.
"""

import time
from collections.abc import Iterator
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from app.config import get_settings
from app.integrations.errors import AuthExpired, IntegrationError, TemporaryError
from app.integrations.http import RateLimited, ReadOnlyApiClient
from app.integrations.shopee.auth import api_host, sign

ORDER_LIST_PATH = "/api/v2/order/get_order_list"
ORDER_DETAIL_PATH = "/api/v2/order/get_order_detail"
ESCROW_PATH = "/api/v2/payment/get_escrow_detail"
SHOP_INFO_PATH = "/api/v2/shop/get_shop_info"
SHOP_PERFORMANCE_PATH = "/api/v2/account_health/get_shop_performance"
COMMENT_PATH = "/api/v2/product/get_comment"
ADS_DAILY_PATH = "/api/v2/ads/get_all_cpc_ads_daily_performance"
ITEM_LIST_PATH = "/api/v2/product/get_item_list"
ITEM_INFO_PATH = "/api/v2/product/get_item_base_info"
MODEL_LIST_PATH = "/api/v2/product/get_model_list"
BOOSTED_LIST_PATH = "/api/v2/product/get_boosted_list"
VEHICLE_PATH = "/api/v2/product/get_vehicle_list_by_compatibility_detail"
# Devoluções. Doc. oficial consultada em 04/12/2026 (página aberta no navegador):
#   https://open.shopee.com/documents/v2/v2.returns.get_return_list?module=102&type=1
#   page_no/page_size (até 100), create_time_from/to (no máximo 15 dias), resposta com
#   "more" e "return" [{return_sn, order_sn, status, reason, text_reason, refund_amount,
#   create_time, update_time, item: [{item_id, model_id, name, amount, item_sku, variation_sku}]}].
RETURN_LIST_PATH = "/api/v2/returns/get_return_list"
# Visitas. Doc. oficial consultada em 04/12/2026 (página aberta no navegador):
#   https://open.shopee.com/documents/v2/v2.product.get_item_extra_info?module=89&type=1
#   item_id_list (até 50) → item_list [{item_id, sale, views, likes, rating_star, comment_count}];
#   "views" = visitas acumuladas do anúncio.
ITEM_EXTRA_PATH = "/api/v2/product/get_item_extra_info"
RETURN_PAGE = 100
ITEM_PAGE = 100
ITEM_INFO_BATCH = 50
COMMENT_PAGE = 100
COMMENT_MAX = 500  # limite da API
DETAIL_BATCH = 50
ORDER_PAGE = 100
MAX_WINDOW = timedelta(days=15)
_UTC = ZoneInfo("UTC")

# Erros que valem tentar de novo depois de alguns segundos.
_TEMPORARY = {"error_server", "error_network", "error_busy", "error_inner", "error_data"}
# Erros de acesso: renova o token uma vez antes de desistir.
_AUTH = {"error_auth", "common.error_auth", "invalid_access_token", "error_token", "invalid_acceess_token"}


def to_timestamp(dt_utc: datetime) -> int:
    """UTC (sem fuso) → segundos desde 1970, como a Shopee espera."""
    return int(dt_utc.replace(tzinfo=_UTC).timestamp())


def from_timestamp(value: Any) -> datetime | None:
    """Segundos desde 1970 → UTC sem fuso (padrão do banco)."""
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return datetime.fromtimestamp(number, _UTC).replace(tzinfo=None) if number > 0 else None


class ShopeeClient(ReadOnlyApiClient):
    label = "Shopee"

    def __init__(self, token_provider, shop_id: int | str, *, http: httpx.Client | None = None, **kwargs) -> None:
        self.base_url = api_host()
        super().__init__(token_provider, http=http, **kwargs)
        self._shop_id = int(shop_id)

    # A Shopee não usa o cabeçalho Authorization: tudo vai assinado na query.
    def _get_once(self, path: str, params: dict[str, Any]) -> Any:
        token = self._tokens.get_token()
        self._limiter.wait()
        data, status = self._call(path, params, token)
        error = str(data.get("error") or "")
        if status == 401 or error in _AUTH:
            token = self._tokens.get_token(force_refresh=True)
            data, status = self._call(path, params, token)
            error = str(data.get("error") or "")
            if status == 401 or error in _AUTH:
                raise AuthExpired("A Shopee recusou o acesso. Clique em “Conectar de novo”.")
        if status == 429 or error == "error_rate_limit" or "rate_limit" in error:
            raise RateLimited(self.label, 30.0)
        if status >= 500 or error in _TEMPORARY:
            raise TemporaryError(f"A Shopee está instável ({error or status}). Tentando de novo.")
        if error == "error_permission" or status == 403:
            raise IntegrationError(f"O app da Shopee não tem permissão para ler {path}. Confira o tipo do app "
                                   "no Console e conecte de novo.")
        if error:
            raise IntegrationError(f"A Shopee recusou a consulta {path} ({error}): "
                                   f"{str(data.get('message') or '')[:200]}")
        if status != 200:
            raise IntegrationError(f"A Shopee recusou a consulta {path} (erro {status}).")
        # Quase todas as respostas vêm dentro de "response"; a get_shop_info vem na raiz;
        # a do Shopee Ads é uma lista.
        if isinstance(data.get("response"), (dict, list)):
            return data["response"]
        return data

    def _call(self, path: str, params: dict[str, Any], token: str) -> tuple[dict, int]:
        timestamp = int(time.time())
        query = {
            **params,
            "partner_id": int(get_settings().shopee_partner_id.strip()),
            "timestamp": timestamp,
            "access_token": token,
            "shop_id": self._shop_id,
            "sign": sign(path, timestamp, token, self._shop_id),
        }
        try:
            response = self._http.get(path, params=query, headers={"Accept": "application/json"})
        except httpx.HTTPError as exc:
            raise TemporaryError("Sem conexão com a Shopee no momento.") from exc
        try:
            data = response.json()
        except ValueError:
            data = {}
        return (data if isinstance(data, dict) else {}), response.status_code

    # --- Pedidos ---------------------------------------------------------------

    def iter_order_sns(self, since_utc: datetime, until_utc: datetime, *,
                       field: str = "update_time") -> Iterator[str]:
        """Números (order_sn) dos pedidos criados/atualizados no período.

        A Shopee aceita no máximo 15 dias por consulta: períodos maiores são
        lidos em fatias. Cada fatia é paginada pelo cursor.
        """
        start = since_utc
        while start < until_utc:
            end = min(start + MAX_WINDOW - timedelta(seconds=1), until_utc)
            cursor = ""
            while True:
                page = self._get(ORDER_LIST_PATH, {
                    "time_range_field": field,
                    "time_from": to_timestamp(start),
                    "time_to": to_timestamp(end),
                    "page_size": ORDER_PAGE,
                    "cursor": cursor,
                    "response_optional_fields": "order_status",
                })
                for order in page.get("order_list") or []:
                    if order.get("order_sn"):
                        yield str(order["order_sn"])
                cursor = str(page.get("next_cursor") or "")
                if not page.get("more") or not cursor:
                    break
            start = end + timedelta(seconds=1)

    def get_order_details(self, order_sns: list[str], fields: str) -> list[dict]:
        """Detalhes dos pedidos (até 50 por consulta; listas maiores são divididas)."""
        orders: list[dict] = []
        for i in range(0, len(order_sns), DETAIL_BATCH):
            page = self._get(ORDER_DETAIL_PATH, {"order_sn_list": ",".join(order_sns[i:i + DETAIL_BATCH]),
                                                 "response_optional_fields": fields})
            orders.extend(o for o in page.get("order_list") or [] if isinstance(o, dict) and o.get("order_sn"))
        return orders

    def get_escrow_detail(self, order_sn: str) -> dict:
        """Taxas e valor a receber de um pedido."""
        return self._get(ESCROW_PATH, {"order_sn": order_sn})

    def get_shop_info(self) -> dict:
        """Nome, situação da loja e validade da autorização."""
        return self._get(SHOP_INFO_PATH, {})

    def iter_comments(self) -> Iterator[dict]:
        """Avaliações da loja (as mais recentes, até 500 — limite da Shopee)."""
        cursor, seen = "", 0
        while True:
            page = self._get(COMMENT_PATH, {"cursor": cursor, "page_size": COMMENT_PAGE})
            items = page.get("item_comment_list") or []
            for item in items:
                yield item
            seen += len(items)
            cursor = str(page.get("next_cursor") or "")
            if not page.get("more") or not cursor or not items or seen >= COMMENT_MAX:
                return

    def iter_item_ids(self, statuses: tuple[str, ...] = ("NORMAL", "UNLIST")) -> Iterator[int]:
        """Ids dos anúncios da loja (ativos e pausados)."""
        offset = 0
        while True:
            page = self._get(ITEM_LIST_PATH, {"offset": offset, "page_size": ITEM_PAGE, "item_status": list(statuses)})
            for item in page.get("item") or []:
                if item.get("item_id"):
                    yield int(item["item_id"])
            if not page.get("has_next_page"):
                return
            offset = int(page.get("next_offset") or offset + ITEM_PAGE)

    def get_items_info(self, item_ids: list[int]) -> list[dict]:
        """Detalhes dos anúncios (até 50 por consulta)."""
        out = []
        for i in range(0, len(item_ids), ITEM_INFO_BATCH):
            chunk = item_ids[i:i + ITEM_INFO_BATCH]
            page = self._get(ITEM_INFO_PATH, {"item_id_list": ",".join(str(x) for x in chunk)})
            out += page.get("item_list") or []
        return out

    def get_boosted_list(self) -> list[dict]:
        """Anúncios impulsionados agora: [{"item_id", "cool_down_second"}] (tempo que falta, em segundos)."""
        return list(self._get(BOOSTED_LIST_PATH, {}).get("item_list") or [])

    def get_model_list(self, item_id: int | str) -> dict:
        """Variações do anúncio (tier_variation + model)."""
        return self._get(MODEL_LIST_PATH, {"item_id": int(item_id)})

    def get_vehicles(self, level: str, **ids: int) -> list[dict]:
        """Veículos por nível: Brand, Model (brand_id), Year (+model_id), Version (+year_id)."""
        params = {"compatibility_details": level, "language": "pt-br",
                  **{k: int(v) for k, v in ids.items() if v}}
        return self._get(VEHICLE_PATH, params).get("vehicle_list") or []

    def get_ads_daily(self, start: date, end: date) -> list[dict]:
        """Shopee Ads da loja, dia a dia (até 1 mês por consulta; início ≠ fim)."""
        data = self._get(ADS_DAILY_PATH, {"start_date": start.strftime("%d-%m-%Y"),
                                          "end_date": end.strftime("%d-%m-%Y")})
        return data if isinstance(data, list) else []

    def get_items_extra(self, item_ids: list[int]) -> list[dict]:
        """Visitas e vendas acumuladas dos anúncios (até 50 por consulta; listas maiores são divididas)."""
        out = []
        for i in range(0, len(item_ids), ITEM_INFO_BATCH):
            chunk = item_ids[i:i + ITEM_INFO_BATCH]
            page = self._get(ITEM_EXTRA_PATH, {"item_id_list": ",".join(str(x) for x in chunk)})
            out += [row for row in page.get("item_list") or [] if isinstance(row, dict)]
        return out

    def iter_returns(self, since_utc: datetime, until_utc: datetime) -> Iterator[dict]:
        """Devoluções/reembolsos criados no período (fatias de 15 dias, como a Shopee exige)."""
        start = since_utc
        while start < until_utc:
            end = min(start + MAX_WINDOW - timedelta(seconds=1), until_utc)
            page_no = 0
            while page_no < 50:  # trava de segurança
                page = self._get(RETURN_LIST_PATH, {
                    "page_no": page_no, "page_size": RETURN_PAGE,
                    "create_time_from": to_timestamp(start), "create_time_to": to_timestamp(end),
                })
                rows = page.get("return") or []
                yield from (r for r in rows if isinstance(r, dict))
                if not page.get("more") or not rows:
                    break
                page_no += 1
            start = end + timedelta(seconds=1)

    def get_shop_performance(self) -> dict:
        """Saúde da loja (Account Health): nota geral e indicadores com as metas."""
        return self._get(SHOP_PERFORMANCE_PATH, {})
