"""Etiquetas de envio da Shopee (API v2 oficial) — o único lugar que faz POST na Shopee.

Documentação oficial consultada em 30/11/2026 (texto colado pelo usuário):
- GET  /api/v2/logistics/get_tracking_number
  https://open.shopee.com/documents/v2/v2.logistics.get_tracking_number?module=95&type=1
  o código de rastreio só existe depois que o envio foi organizado (ship_order);
- POST /api/v2/logistics/get_shipping_document_parameter  (tipo de etiqueta sugerido)
- POST /api/v2/logistics/create_shipping_document          (cria a tarefa da etiqueta)
- POST /api/v2/logistics/get_shipping_document_result      (READY | PROCESSING | FAILED)
  consultada de novo em 03/12/2026 (texto colado pelo usuário): pedido cujo documento ainda não
  foi gerado volta com fail_error "logistics.shipping_document_should_print_first". O painel usa
  isso também para saber se o documento já foi gerado ("Gerar documento": Em aberto × Concluído).
- POST /api/v2/logistics/download_shipping_document        (devolve o arquivo)
  https://open.shopee.com/documents/v2/v2.logistics.<nome>?module=95&type=1
  até 50 pedidos por chamada; o download junta só pedidos da mesma transportadora.

Por que POST aqui: a Shopee exige POST até para GERAR a etiqueta. Isso não muda o
pedido, o preço, o estoque nem fala com o comprador — só prepara o arquivo para
imprimir (o mesmo que o botão "Imprimir etiqueta" do Seller Centre). Organizar o envio
(ship_order), que muda o pedido, NÃO é feito pelo painel.
"""

import time
from typing import Any

import httpx

from app.config import get_settings
from app.integrations.errors import AuthExpired, IntegrationError, TemporaryError
from app.integrations.http import LabelNotReady
from app.integrations.shopee.auth import api_host, sign

TIMEOUT = httpx.Timeout(60.0)
TRACKING_PATH = "/api/v2/logistics/get_tracking_number"
PARAMETER_PATH = "/api/v2/logistics/get_shipping_document_parameter"
CREATE_PATH = "/api/v2/logistics/create_shipping_document"
RESULT_PATH = "/api/v2/logistics/get_shipping_document_result"
DOWNLOAD_PATH = "/api/v2/logistics/download_shipping_document"
_AUTH = {"error_auth", "common.error_auth", "invalid_access_token", "error_token"}


class ShopeeLabels:
    """Gera e baixa a etiqueta (PDF) de pedidos da Shopee já organizados para envio."""

    def __init__(self, token_provider, shop_id: int | str, *, http: httpx.Client | None = None,
                 sleep=time.sleep, wait_ready: float = 20.0) -> None:
        self._tokens = token_provider
        self._shop_id = int(shop_id)
        self._http = http or httpx.Client(base_url=api_host(), timeout=TIMEOUT)
        self._own_http = http is None
        self._sleep = sleep
        self._wait_ready = wait_ready

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        if self._own_http:
            self._http.close()

    # --- chamadas ------------------------------------------------------------------

    def _query(self, path: str, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        token = self._tokens.get_token()
        timestamp = int(time.time())
        return {**(extra or {}), "partner_id": int(get_settings().shopee_partner_id.strip()),
                "timestamp": timestamp, "access_token": token, "shop_id": self._shop_id,
                "sign": sign(path, timestamp, token, self._shop_id)}

    def _send(self, method: str, path: str, *, params: dict | None = None, body: dict | None = None):
        try:
            if method == "GET":
                return self._http.get(path, params=self._query(path, params))
            return self._http.post(path, params=self._query(path), json=body or {},
                                   headers={"Content-Type": "application/json"})
        except httpx.HTTPError as exc:
            raise TemporaryError("Sem conexão com a Shopee no momento.") from exc

    def _json(self, response: httpx.Response) -> dict:
        try:
            data = response.json()
        except ValueError:
            data = {}
        data = data if isinstance(data, dict) else {}
        error = str(data.get("error") or "")
        if response.status_code == 401 or error in _AUTH:
            raise AuthExpired("A Shopee recusou o acesso. Clique em “Conectar de novo”.")
        if response.status_code == 429 or response.status_code >= 500:
            raise TemporaryError("A Shopee está instável. Tente de novo em instantes.")
        if error and error != "common.batch_api_all_failed":
            raise IntegrationError(f"Shopee: {data.get('message') or error}")
        return data.get("response") or {}

    def get_tracking_number(self, order_sn: str, package_number: str | None) -> str | None:
        """Código de rastreio (vazio enquanto o envio não foi organizado na Shopee)."""
        params = {"order_sn": order_sn, **({"package_number": package_number} if package_number else {})}
        return self._json(self._send("GET", TRACKING_PATH, params=params)).get("tracking_number") or None

    def document_status(self, orders: list[dict]) -> dict[str, str]:
        """Situação do documento de envio de cada pedido: READY (gerado), PROCESSING, FAILED ou
        NOT_CREATED (ainda não gerado). ``orders``: [{"order_sn", "package_number"?}]. Só consulta."""
        out: dict[str, str] = {}
        for i in range(0, len(orders), 50):
            keys = [{k: v for k, v in o.items() if k in ("order_sn", "package_number") and v} for o in orders[i:i + 50]]
            # O resultado é por tipo de documento: pergunta pelo tipo que a Shopee sugere para o pedido (o mesmo
            # que o Seller Centre usa ao "Gerar documento"); sem o tipo, um documento gerado lá pode não
            # aparecer como pronto (18/12/2026: 27 documentos gerados continuavam "Em aberto" no painel).
            types = {}
            for row in self._json(self._send("POST", PARAMETER_PATH, body={"order_list": keys})).get("result_list") or []:
                if row.get("suggest_shipping_document_type"):
                    types[str(row.get("order_sn"))] = row["suggest_shipping_document_type"]
            body = {"order_list": [{**k, **({"shipping_document_type": types[k["order_sn"]]}
                                            if k["order_sn"] in types else {})} for k in keys]}
            for row in self._json(self._send("POST", RESULT_PATH, body=body)).get("result_list") or []:
                sn = str(row.get("order_sn") or "")
                if not sn:
                    continue
                if row.get("status"):
                    out[sn] = str(row["status"])
                elif row.get("fail_error"):
                    # Qualquer recusa (ainda não gerado, documento vencido, envio reorganizado...) = não está
                    # pronto. Antes só "should_print_first" contava, e um pedido que já esteve "Embalado"
                    # ficava assim mesmo voltando a "Em aberto" na Shopee (18/12/2026).
                    out[sn] = "NOT_CREATED"
        return out

    def labels_pdf(self, orders: list[dict]) -> tuple[list[bytes], dict[str, str]]:
        """Gera e baixa as etiquetas. ``orders``: [{"order_sn", "package_number"?}] (até 50).

        Devolve (arquivos PDF, {order_sn: motivo}) — um pedido que não deu não impede os outros.
        """
        failed: dict[str, str] = {}
        ready: list[dict] = []
        for order in orders:
            tracking = self.get_tracking_number(order["order_sn"], order.get("package_number"))
            if not tracking:
                failed[order["order_sn"]] = ("O envio ainda não foi organizado na Shopee (sem código de rastreio). "
                                             "Organize em Minhas vendas → Enviar e tente de novo.")
            else:
                ready.append({**order, "tracking_number": tracking})
        if not ready:
            return [], failed
        keys = [{k: v for k, v in o.items() if k in ("order_sn", "package_number") and v} for o in ready]
        types = {}
        for row in self._json(self._send("POST", PARAMETER_PATH, body={"order_list": keys})).get("result_list") or []:
            if row.get("fail_error"):
                failed[row.get("order_sn")] = row.get("fail_message") or row["fail_error"]
            else:
                types[row.get("order_sn")] = row.get("suggest_shipping_document_type") or "THERMAL_AIR_WAYBILL"
        ready = [o for o in ready if o["order_sn"] in types]
        if not ready:
            return [], failed
        create = [{**{k: v for k, v in o.items() if k in ("order_sn", "package_number", "tracking_number") and v},
                   "shipping_document_type": types[o["order_sn"]]} for o in ready]
        for row in self._json(self._send("POST", CREATE_PATH, body={"order_list": create})).get("result_list") or []:
            if row.get("fail_error"):
                failed[row.get("order_sn")] = row.get("fail_message") or row["fail_error"]
        ready = [o for o in ready if o["order_sn"] not in failed]
        pending = {o["order_sn"] for o in ready}
        waited = 0.0
        while pending and waited <= self._wait_ready:
            body = {"order_list": [{k: v for k, v in o.items() if k in ("order_sn", "package_number") and v}
                                   for o in ready if o["order_sn"] in pending]}
            for row in self._json(self._send("POST", RESULT_PATH, body=body)).get("result_list") or []:
                sn = row.get("order_sn")
                if row.get("status") == "READY":
                    pending.discard(sn)
                elif row.get("status") == "FAILED" or row.get("fail_error"):
                    failed[sn] = row.get("fail_message") or "A Shopee não conseguiu gerar a etiqueta."
                    pending.discard(sn)
            if pending:
                self._sleep(2.0)
                waited += 2.0
        for sn in pending:
            failed[sn] = "A Shopee ainda está gerando a etiqueta. Tente de novo em um minuto."
        files = []
        for o in ready:
            if o["order_sn"] in failed:
                continue
            body = {"shipping_document_type": types[o["order_sn"]],
                    "order_list": [{k: v for k, v in o.items() if k in ("order_sn", "package_number") and v}]}
            response = self._send("POST", DOWNLOAD_PATH, body=body)
            if response.status_code == 200 and response.content[:4] == b"%PDF":
                files.append(response.content)
            else:
                try:
                    self._json(response)
                    failed[o["order_sn"]] = "A Shopee não devolveu o arquivo da etiqueta."
                except (IntegrationError, LabelNotReady) as exc:
                    if isinstance(exc, (AuthExpired, TemporaryError)):
                        raise
                    failed[o["order_sn"]] = str(exc)
        return files, failed
