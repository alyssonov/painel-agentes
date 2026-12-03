"""ESCRITA na Shopee — pausar/reativar, preço e compatibilidade dos anúncios.

ATENÇÃO: este módulo só pode ser importado pelo ActionGateway (app/core/actions.py). Um teste
automático garante isso. Nada é enviado sem aprovação, e no modo simulação nada sai.

Documentação oficial consultada em 30/11/2026 (texto colado pelo usuário):
- POST /api/v2/product/unlist_item  {"item_list": [{"item_id", "unlist": true|false}]}
  https://open.shopee.com/documents/v2/v2.product.unlist_item?module=89&type=1
  (até 50; anúncio em promoção não pode ser pausado; failure_list/success_list).
- POST /api/v2/product/update_price {"item_id", "price_list": [{"model_id": 0, "original_price"}]}
  https://open.shopee.com/documents/v2/v2.product.update_price?module=89&type=1
  (model_id 0 = anúncio sem variações; no Brasil, até 2 casas decimais; em promoção não muda).
- POST /api/v2/product/update_item  {"item_id", "compatibility_info": {"vehicle_info_list": [...]}}
  https://open.shopee.com/documents/v2/v2.product.update_item?module=89&type=1
  e guia "AUTO PARTS: COMPATIBILIDADE DE AUTOPEÇAS": a lista enviada SUBSTITUI a atual —
  é preciso mandar a lista atual + os novos.
- POST /api/v2/product/boost_item {"item_id_list": [até 5]}  (consultado em 03/12/2026, texto colado
  pelo usuário): https://open.shopee.com/documents/v2/v2.product.boost_item?module=89&type=1
  Resposta: success_list.item_id_list e failure_list [{item_id, failed_reason}] (ex.: "can not boost
  item repeatedly" — o anúncio ainda está impulsionado ou em espera).
"""

import time

import httpx

from app.config import get_settings
from app.integrations.errors import AuthExpired, IntegrationError, TemporaryError
from app.integrations.shopee.auth import api_host, sign

TIMEOUT = httpx.Timeout(30.0)
UNLIST_PATH = "/api/v2/product/unlist_item"
PRICE_PATH = "/api/v2/product/update_price"
UPDATE_ITEM_PATH = "/api/v2/product/update_item"
BOOST_PATH = "/api/v2/product/boost_item"
BOOST_MAX = 5
_AUTH = {"error_auth", "common.error_auth", "invalid_access_token", "error_token"}


class ShopeeWriter:
    def __init__(self, token_provider, shop_id: int | str, *, http: httpx.Client | None = None) -> None:
        self._tokens = token_provider
        self._shop_id = int(shop_id)
        self._http = http or httpx.Client(base_url=api_host(), timeout=TIMEOUT)
        self._own_http = http is None

    def __enter__(self) -> "ShopeeWriter":
        return self

    def __exit__(self, *_exc) -> None:
        if self._own_http:
            self._http.close()

    def _post(self, path: str, body: dict) -> dict:
        token = self._tokens.get_token()
        timestamp = int(time.time())
        query = {"partner_id": int(get_settings().shopee_partner_id.strip()), "timestamp": timestamp,
                 "access_token": token, "shop_id": self._shop_id,
                 "sign": sign(path, timestamp, token, self._shop_id)}
        try:
            response = self._http.post(path, params=query, json=body, headers={"Content-Type": "application/json"})
        except httpx.HTTPError as exc:
            raise TemporaryError("Sem conexão com a Shopee. Nada foi alterado.") from exc
        try:
            data = response.json()
        except ValueError:
            data = {}
        data = data if isinstance(data, dict) else {}
        error = str(data.get("error") or "")
        if response.status_code == 401 or error in _AUTH:
            raise AuthExpired("A Shopee recusou o acesso. Conecte de novo e tente outra vez.")
        if response.status_code >= 500 or response.status_code == 429:
            raise TemporaryError("A Shopee está instável. Tente de novo.")
        if error:
            raise IntegrationError(f"A Shopee recusou: {data.get('message') or error}")
        return data.get("response") or {}

    @staticmethod
    def _check_lists(resp: dict, what: str) -> None:
        failed = resp.get("failure_list") or []
        if failed:
            raise IntegrationError(f"A Shopee não aplicou {what}: {failed[0].get('failed_reason') or 'motivo não informado'}")

    def boost_items(self, item_ids: list[int | str]) -> tuple[list[int], dict[int, str]]:
        """Impulsiona até 5 anúncios. Devolve (impulsionados, {item_id: motivo da falha})."""
        ids = [int(i) for i in item_ids][:BOOST_MAX]
        if not ids:
            return [], {}
        resp = self._post(BOOST_PATH, {"item_id_list": ids})
        ok = [int(i) for i in ((resp.get("success_list") or {}).get("item_id_list") or [])]
        failed = {int(f.get("item_id") or 0): str(f.get("failed_reason") or "motivo não informado")
                  for f in resp.get("failure_list") or []}
        return ok, failed

    def set_unlisted(self, item_id: int | str, unlist: bool) -> None:
        """Pausa (unlist=True) ou reativa (unlist=False) o anúncio."""
        resp = self._post(UNLIST_PATH, {"item_list": [{"item_id": int(item_id), "unlist": bool(unlist)}]})
        self._check_lists(resp, "a mudança")

    def update_price(self, item_id: int | str, price_cents: int, model_id: int | str = 0) -> None:
        """Novo preço: do anúncio sem variações (model_id 0) ou de uma variação."""
        if price_cents < 100:
            raise IntegrationError("Preço inválido.")
        resp = self._post(PRICE_PATH, {"item_id": int(item_id), "price_list": [
            {"model_id": int(model_id or 0), "original_price": round(price_cents / 100, 2)}]})
        self._check_lists(resp, "o preço")

    def update_text(self, item_id: int | str, title: str | None, description: str) -> None:
        """Novo título (opcional) e descrição (update_item com item_name e description)."""
        body: dict = {"item_id": int(item_id), "description": (description or "").strip()}
        if not body["description"]:
            raise IntegrationError("Descrição vazia.")
        if title:
            body["item_name"] = " ".join(title.split())
        self._post(UPDATE_ITEM_PATH, body)

    def set_compatibility(self, item_id: int | str, vehicles: list[dict]) -> None:
        """Lista COMPLETA de veículos do anúncio (substitui a atual)."""
        clean = [{k: int(v) for k, v in veh.items() if k in ("brand_id", "model_id", "year_id", "version_id") and v}
                 for veh in vehicles]
        clean = [v for v in clean if v.get("brand_id") and v.get("model_id")]
        if not clean:
            raise IntegrationError("Nenhum veículo válido para enviar.")
        self._post(UPDATE_ITEM_PATH, {"item_id": int(item_id), "compatibility_info": {"vehicle_info_list": clean}})
