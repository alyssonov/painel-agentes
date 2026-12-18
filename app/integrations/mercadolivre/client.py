"""Cliente da API do Mercado Livre — LEITURA.

Escritas (responder perguntas) NÃO ficam aqui: ficam em um módulo separado,
usado apenas pelo ActionGateway, que exige aprovação e respeita o DRY_RUN.

Documentação oficial consultada em 06/11/2026 (via busca; o portal recusa leitura automática):
- Perguntas: https://developers.mercadolivre.com.br/pt-br/gerenciamento-perguntas-respostas
- Vendas:    https://developers.mercadolivre.com.br/pt-br/gerenciamento-de-vendas
- Packs:     https://developers.mercadolivre.com.br/pt-br/gestao-packs

Endpoints usados (todos GET):
  /users/me                         conta do vendedor e reputação
  /questions/search?seller_id=...   perguntas (api_version=4)
  /questions/{id}                   situação atual de uma pergunta
  /items?ids=...                    títulos dos anúncios (até 20 por chamada)
  /items/{id}                       ficha do anúncio (preço, estoque, atributos)
  /items/{id}/description           descrição do anúncio
  /orders/search?seller=...         vendas, com a taxa (sale_fee) de cada item
  /users/{id}/items/search          ids de todos os anúncios da loja (modo scan acima de 1000)
  /shipments/{id}                   situação do envio (pendente, pronto para enviar, enviado...)
  /shipments/{id}/sla               prazo limite de despacho (expected_date)
  /messages/unread, /messages/packs/{pack}/sellers/{seller}   pós-venda (sempre mark_as_read=false)
  /post-purchase/v1/claims/...      reclamações (busca, detalhe, se afeta a reputação)
  /visits/items, /items/{id}/visits/time_window   visitas dos anúncios (ver "Visitas" abaixo)
  /seller-promotions/...           promoções da loja e anúncios de cada uma (ver "Promoções" abaixo)
    https://developers.mercadolivre.com.br/pt-br/gerenciamento-de-envios
    https://developers.mercadolivre.com.br/pt-br/mercado-envios-agora (consultado em 10/11/2026)
    https://developers.mercadolivre.com.br/itens-e-buscas

Mercado Ads — "Product Ads para Catálogo e User Products" (texto copiado do navegador pelo
usuário em 27/11/2026; página atualizada em 19/10/2026). Só os endpoints NOVOS (os antigos
de /product_ads/items, /campaigns/{id}/metrics e /ads/search foram desligados em 27/05/2026):
  /advertising/advertisers?product_id=PADS                     anunciante (Api-Version: 1; 404 = sem Product Ads)
  /advertising/{site}/advertisers/{adv}/product_ads/campaigns/search   campanhas + métricas do período
  /advertising/{site}/product_ads/campaigns/{id}?aggregation_type=DAILY métricas diárias de uma campanha
  /advertising/{site}/advertisers/{adv}/product_ads/ad_groups/search   anúncios (Ad Groups) + métricas
  Métricas: até 90 dias para trás; atualizadas às 10h (horário de Brasília). api-version: 2.
"""

from collections.abc import Iterator
from datetime import datetime
from zoneinfo import ZoneInfo

from app.integrations.errors import AuthExpired, IntegrationError, TemporaryError
from app.integrations.http import ReadOnlyApiClient

BASE_URL = "https://api.mercadolibre.com"
QUESTIONS_PAGE = 50
ORDERS_PAGE = 50
ITEMS_BATCH = 20
ITEMS_PAGE = 100
MESSAGES_PAGE = 20
MAX_MESSAGES = 100  # conversas pós-venda são curtas; o agente só usa as últimas
CLAIMS_PAGE = 30
MAX_CLAIMS_HISTORY = 3000
REVIEWS_PAGE = 50
ADS_PAGE = 50
ADS_GROUPS_PAGE = 200
ADS_MAX = 2000  # limit + offset não pode passar de 10.000; a loja tem bem menos
PROMOTIONS_PAGE = 50  # máximo da API
PROMOTIONS_MAX = 500
PROMOTION_ITEMS_MAX = 2000
# Métricas pedidas (só o necessário para investimento, receita, vendas e retorno).
ADS_METRICS = "clicks,prints,cost,acos,roas,direct_amount,indirect_amount,total_amount,units_quantity," \
              "advertising_items_quantity"
ADS_GROUP_METRICS = "CLICKS,PRINTS,COST,DIRECT_AMOUNT,INDIRECT_AMOUNT,TOTAL_AMOUNT,UNITS_QUANTITY," \
                    "ADVERTISING_ITEMS_QUANTITY,ACOS,ROAS"
_UTC = ZoneInfo("UTC")


def to_ml_datetime(dt_utc: datetime) -> str:
    """UTC (sem fuso) → formato ISO com fuso que o Mercado Livre aceita nos filtros."""
    return dt_utc.replace(tzinfo=_UTC).strftime("%Y-%m-%dT%H:%M:%S.000-00:00")


class MLClient(ReadOnlyApiClient):
    label = "Mercado Livre"
    base_url = BASE_URL

    def get_me(self) -> dict:
        """GET /users/me — id, apelido e reputação do vendedor."""
        return self._get("/users/me") or {}

    def iter_questions(self, seller_id: int | str, *, status: str | None = None) -> Iterator[dict]:
        """GET /questions/search — perguntas do vendedor, das mais novas para as mais antigas."""
        offset = 0
        while True:
            data = self._get("/questions/search", {
                "seller_id": seller_id, "api_version": 4, "status": status,
                "sort_fields": "date_created", "sort_types": "DESC",
                "limit": QUESTIONS_PAGE, "offset": offset,
            }) or {}
            questions = data.get("questions") or []
            yield from questions
            offset += len(questions)
            total = data.get("total")
            if not questions or len(questions) < QUESTIONS_PAGE or (total is not None and offset >= int(total)):
                return

    def get_question(self, question_id: str) -> dict | None:
        """GET /questions/{id} — situação atual de uma pergunta (api_version=4)."""
        return self._get(f"/questions/{question_id}", {"api_version": 4})

    def get_items(self, item_ids: list[str]) -> list[dict]:
        """GET /items?ids=... — dados básicos dos anúncios (em lotes de 20)."""
        items: list[dict] = []
        for start in range(0, len(item_ids), ITEMS_BATCH):
            batch = item_ids[start:start + ITEMS_BATCH]
            try:
                data = self._get("/items", {"ids": ",".join(batch), "attributes": "id,title,permalink,price"}) or []
            except (AuthExpired, TemporaryError):
                raise
            except IntegrationError:  # consulta em lote recusada: um por vez
                items += [item for item in (self.get_item(item_id) for item_id in batch) if item]
                continue
            if isinstance(data, dict):  # um anúncio só pode vir sem a "embalagem" da consulta múltipla
                data = [{"code": 200, "body": data}]
            for entry in data if isinstance(data, list) else []:
                if isinstance(entry, dict) and entry.get("code") == 200 and isinstance(entry.get("body"), dict):
                    items.append(entry["body"])
        return items

    def get_item(self, item_id: str) -> dict | None:
        """GET /items/{id} — dados do anúncio usados para responder perguntas."""
        return self._get(f"/items/{item_id}")

    def get_item_description(self, item_id: str) -> str:
        """GET /items/{id}/description — texto da descrição (vazio se não houver)."""
        data = self._get(f"/items/{item_id}/description") or {}
        return data.get("plain_text") or ""

    def get_price_to_win(self, item_id: str) -> dict | None:
        """GET /items/{id}/price_to_win?version=v2 — disputa do catálogo: situação, preço para ganhar,
        vencedor e motivos (doc. "Competição", .../pt-br/concorrencia-em-catalogo, colada em 03/12/2026)."""
        return self._get(f"/items/{item_id}/price_to_win", {"version": "v2"})

    def get_full_stock(self, inventory_id: str) -> dict | None:
        """GET /inventories/{id}/stock/fulfillment — estoque no Full: disponível e não disponível com
        o motivo (doc. "Envios Fulfillment", .../pt-br/envios-fulfillment, colada em 03/12/2026)."""
        return self._get(f"/inventories/{inventory_id}/stock/fulfillment", {"include_attributes": "conditions"})

    def get_trends(self, category_id: str | None = None) -> list[dict]:
        """GET /trends/MLB[/{categoria}] — 50 buscas em alta (doc. "Tendências",
        https://developers.mercadolivre.com.br/pt-br/tendencias, colada em 03/12/2026): as 10 primeiras
        crescem mais, as 20 seguintes são as mais buscadas, as 20 últimas as mais populares."""
        path = f"/trends/MLB/{category_id}" if category_id else "/trends/MLB"
        data = self._get(path)
        return data if isinstance(data, list) else []

    def get_compat_domains(self, site_id: str = "MLB") -> list[dict]:
        """GET /catalog/dumps/domains/{site}/compatibilities — que domínio de veículos vale para cada
        domínio de peça (doc. "Compatibilidades entre itens e produtos de Autopeças", 30/11/2026)."""
        data = self._get(f"/catalog/dumps/domains/{site_id}/compatibilities")
        return data if isinstance(data, list) else []

    def get_catalog_domain(self, domain_id: str) -> dict:
        """GET /catalog_domains/{domain} — atributos do domínio (doc. "Referências de domínios, produtos
        e atributos para Autopeças", consultada em 30/11/2026)."""
        return self._get(f"/catalog_domains/{domain_id}") or {}

    def get_item_compatibilities(self, item_id: str) -> list[dict]:
        """GET /items/{id}/compatibilities — veículos compatíveis do anúncio (só leitura).

        Doc. oficial "Compatibilidades entre itens e produtos de Autopeças" (consultada em
        30/11/2026, texto colado pelo usuário): as do vendedor vêm com o nome do veículo;
        as do catálogo do Mercado Livre vêm resumidas por marca (id nulo + "total").
        """
        data = self._get(f"/items/{item_id}/compatibilities") or {}
        return data.get("products") or []

    def iter_my_item_ids(self, seller_id: int | str, *, status: str = "active",
                         tags: str | None = None) -> Iterator[str]:
        """GET /users/{id}/items/search — ids dos anúncios da loja.

        Até 1000 anúncios usa limit/offset; acima disso, o modo "scan" com scroll_id
        (como manda a documentação "Itens e buscas").
        """
        path = f"/users/{seller_id}/items/search"
        extra = {"tags": tags} if tags else {}
        data = self._get(path, {"status": status, "limit": ITEMS_PAGE, "offset": 0, **extra}) or {}
        total = int((data.get("paging") or {}).get("total") or 0)
        if total <= 1000:
            offset = 0
            while True:
                results = data.get("results") or []
                yield from results
                offset += len(results)
                if not results or offset >= total:
                    return
                data = self._get(path, {"status": status, "limit": ITEMS_PAGE, "offset": offset, **extra}) or {}
        params = {"status": status, "search_type": "scan", "limit": ITEMS_PAGE, **extra}
        data = self._get(path, params) or {}
        while True:
            results = data.get("results") or []
            yield from results
            scroll_id = data.get("scroll_id")
            if not results or not scroll_id:
                return
            data = self._get(path, {**params, "scroll_id": scroll_id}) or {}

    def get_items_full(self, item_ids: list[str]) -> list[dict]:
        """GET /items?ids=... — anúncios com estoque, preço, SKU e variações (lotes de 20)."""
        items: list[dict] = []
        attrs = ("id,title,price,available_quantity,status,permalink,seller_custom_field,attributes,variations,shipping,"
                 "catalog_listing,inventory_id,category_id,thumbnail,secure_thumbnail,listing_type_id")
        for start in range(0, len(item_ids), ITEMS_BATCH):
            batch = item_ids[start:start + ITEMS_BATCH]
            try:
                data = self._get("/items", {"ids": ",".join(batch), "attributes": attrs}) or []
            except (AuthExpired, TemporaryError):
                raise
            except IntegrationError:
                # Plano B: algumas contas/aplicativos recebem 403 na consulta em lote,
                # mas a consulta de um anúncio por vez (GET /items/{id}) funciona.
                items += [item for item in (self.get_item(item_id) for item_id in batch) if item]
                continue
            for entry in data if isinstance(data, list) else []:
                if isinstance(entry, dict) and entry.get("code") == 200 and isinstance(entry.get("body"), dict):
                    items.append(entry["body"])
        return items

    def get_shipment(self, shipment_id: str) -> dict | None:
        """GET /shipments/{id} — situação e tipo logístico do envio."""
        return self._get(f"/shipments/{shipment_id}")

    def get_shipment_window(self, shipment_id: str) -> dict | None:
        """GET /shipments/{id} com x-format-new: true — traz lead_time.pickup_promise {from, to}, a janela da
        coleta (ex.: 12:00–14:00). Doc. oficial "Gerenciamento de envios" (cópia de 16/12/2026,
        https://developers.mercadolivre.com.br/pt_br/gerenciamento-de-envios), relida em 18/12/2026."""
        return self._get(f"/shipments/{shipment_id}", headers={"x-format-new": "true"})

    def get_shipment_costs(self, shipment_id: str) -> dict | None:
        """GET /shipments/{id}/costs — quanto o envio custou para o vendedor (senders[].cost).

        Doc. oficial "Gerenciamento de envios", seção Costs (consultada em 16/12/2026,
        https://developers.mercadolivre.com.br/pt_br/gerenciamento-de-envios), com o
        cabeçalho x-format-new: true.
        """
        return self._get(f"/shipments/{shipment_id}/costs", headers={"x-format-new": "true"})

    # Faturamento (doc. oficial "Relatórios de faturamento", consultada em 16/12/2026:
    # https://developers.mercadolivre.com.br/pt_br/relatorios-de-faturamento). Só leitura.
    def get_billing_periods(self, limit: int = 12) -> list[dict]:
        """GET /billing/integration/monthly/periods — últimos períodos da fatura (máx. 12)."""
        data = self._get("/billing/integration/monthly/periods",
                         {"group": "ML", "document_type": "BILL", "offset": 0, "limit": limit})
        rows = data if isinstance(data, list) else (data or {}).get("results") or []
        return [r for r in rows if isinstance(r, dict)]

    def get_billing_summary(self, key: str) -> dict:
        """GET /billing/integration/periods/key/{key}/summary/details — encargos e bonificações do período."""
        return self._get(f"/billing/integration/periods/key/{key}/summary/details", {"group": "ML"}) or {}

    def get_shipment_sla(self, shipment_id: str) -> dict | None:
        """GET /shipments/{id}/sla — prazo limite para despachar (expected_date)."""
        return self._get(f"/shipments/{shipment_id}/sla")

    def iter_orders(self, seller_id: int | str, *, created_from: datetime,
                    created_to: datetime | None = None) -> Iterator[dict]:
        """GET /orders/search — vendas criadas desde a data (UTC), opcionalmente até outra.

        Doc. oficial "Gerenciamento de vendas" (consultada em 16/12/2026,
        https://developers.mercadolivre.com.br/pt_br/gerenciamento-de-vendas): filtros
        order.date_created.from / order.date_created.to; o ML guarda as vendas criadas até
        12 meses atrás e, na busca como vendedor, deixa de fora as canceladas.
        """
        offset = 0
        params = {"seller": seller_id, "order.date_created.from": to_ml_datetime(created_from),
                  "sort": "date_desc", "limit": ORDERS_PAGE}
        if created_to is not None:
            params["order.date_created.to"] = to_ml_datetime(created_to)
        while True:
            data = self._get("/orders/search", {**params, "offset": offset}) or {}
            results = data.get("results") or []
            yield from results
            offset += len(results)
            total = (data.get("paging") or {}).get("total")
            if not results or len(results) < ORDERS_PAGE or (total is not None and offset >= int(total)):
                return

    # --- Pós-venda (Fase 6) -------------------------------------------------------------
    # Documentação oficial consultada em 10/11/2026:
    #   https://developers.mercadolivre.com.br/pt_br/mensagens-post-venda
    #   https://developers.mercadolivre.com.br/pt_br/mensagens-pendentes
    #   https://developers.mercadolivre.com.br/pt_br/mensagens-bloqueadas
    #   https://developers.mercadolivre.com.br/pt_br/gerenciar-reclamacoes

    def get_unread_conversations(self) -> list[dict]:
        """GET /messages/unread?role=seller — pacotes com mensagens do comprador ainda não lidas."""
        data = self._get("/messages/unread", {"role": "seller", "tag": "post_sale"}) or {}
        return data.get("results") or []

    def get_pack_messages(self, pack_id: str, seller_id: int | str) -> dict:
        """GET /messages/packs/{pack}/sellers/{seller} — conversa do pacote.

        IMPORTANTE: sem mark_as_read=false o Mercado Livre marca as mensagens como
        lidas. O painel só lê: quem decide quando ler é a pessoa, no marketplace.
        """
        path = f"/messages/packs/{pack_id}/sellers/{seller_id}"
        params = {"tag": "post_sale", "mark_as_read": "false", "limit": MESSAGES_PAGE, "offset": 0}
        data = self._get(path, params) or {}
        messages = list(data.get("messages") or [])
        total = int((data.get("paging") or {}).get("total") or 0)
        while len(messages) < min(total, MAX_MESSAGES):
            page = self._get(path, {**params, "offset": len(messages)}) or {}
            more = page.get("messages") or []
            if not more:
                break
            messages += more
        return {**data, "messages": messages}

    def iter_open_claims(self, seller_id: int | str) -> Iterator[dict]:
        """GET /post-purchase/v1/claims/search — reclamações abertas contra a loja."""
        offset = 0
        while True:
            data = self._get("/post-purchase/v1/claims/search", {
                "players.user_id": seller_id, "players.role": "respondent", "status": "opened",
                "limit": CLAIMS_PAGE, "offset": offset,
            }) or {}
            results = data.get("data") or []
            yield from results
            offset += len(results)
            total = (data.get("paging") or {}).get("total")
            if not results or len(results) < CLAIMS_PAGE or (total is not None and offset >= int(total)):
                return

    def get_claim(self, claim_id: str) -> dict | None:
        """GET /post-purchase/v1/claims/{id} — situação atual da reclamação."""
        return self._get(f"/post-purchase/v1/claims/{claim_id}")

    def get_claim_detail(self, claim_id: str) -> dict:
        """GET /post-purchase/v1/claims/{id}/detail — título, problema, responsável e prazo."""
        return self._get(f"/post-purchase/v1/claims/{claim_id}/detail") or {}

    def get_claim_reputation(self, claim_id: str) -> dict:
        """GET /post-purchase/v1/claims/{id}/affects-reputation — se afeta a reputação."""
        return self._get(f"/post-purchase/v1/claims/{claim_id}/affects-reputation") or {}

    # --- Preços (Fase 7) ----------------------------------------------------------------
    # Documentação oficial consultada em 11/11/2026:
    #   https://developers.mercadolivre.com.br/pt_br/referencias-de-precos
    #   https://developers.mercadolivre.com.br/pt_br/automatizacoes-de-precos
    #   https://developers.mercadolivre.com.br/pt_br/api-de-precos

    def get_price_suggestion_items(self, user_id: int | str) -> list[str]:
        """GET /suggestions/user/{id}/items — anúncios que têm referência de preço."""
        data = self._get(f"/suggestions/user/{user_id}/items") or {}
        return [str(i) for i in data.get("items") or []]

    def get_price_suggestion(self, item_id: str) -> dict | None:
        """GET /suggestions/items/{id}/details — preço de referência, concorrência e custos."""
        return self._get(f"/suggestions/items/{item_id}/details")

    def iter_automated_price_items(self, user_id: int | str) -> Iterator[dict]:
        """GET /pricing-automation/users/{id}/items — anúncios com automatização de preços do ML."""
        offset = 0
        while True:
            data = self._get(f"/pricing-automation/users/{user_id}/items", {"offset": offset, "limit": 100}) or {}
            results = data.get("items") or data.get("results") or []
            yield from results
            offset += len(results)
            total = (data.get("paging") or {}).get("total") or data.get("total")
            if not results or len(results) < 100 or (total is not None and offset >= int(total)):
                return

    # --- Avaliações e devoluções (Fase 7) -----------------------------------------------
    # Documentação oficial consultada em 11/11/2026:
    #   https://developers.mercadolivre.com.br/pt_br/opinioes-sobre-um-produto
    #   https://developers.mercadolivre.com.br/pt_br/gerenciar-reclamacoes (busca com range, motivos)

    def get_item_reviews(self, item_id: str, limit: int = REVIEWS_PAGE) -> dict:
        """GET /reviews/item/{id} — média, estrelas e as avaliações do anúncio."""
        return self._get(f"/reviews/item/{item_id}", {"limit": limit, "offset": 0}) or {}

    def iter_claims_since(self, seller_id: int | str, created_after: datetime) -> Iterator[dict]:
        """GET /post-purchase/v1/claims/search — reclamações (encerradas e abertas) criadas desde a data.

        Desde 12/2026 o ML recusa a busca só com players.* e range ("at least one filter parameter must be
        provided"): é preciso um filtro de situação. Por isso lê "closed" e depois "opened", cada uma com
        range=date_created:after:...,before:... (formato conferido com o diagnóstico em 17/12/2026).
        """
        def stamp(value: datetime) -> str:
            return value.replace(tzinfo=_UTC).strftime("%Y-%m-%dT%H:%M:%S.000+00:00")

        window = f"date_created:after:{stamp(created_after)},before:{stamp(datetime.now(_UTC).replace(tzinfo=None))}"
        for status in ("closed", "opened"):
            offset = 0
            while offset < MAX_CLAIMS_HISTORY:
                data = self._get("/post-purchase/v1/claims/search", {
                    "players.user_id": seller_id, "players.role": "respondent", "status": status,
                    "range": window, "limit": CLAIMS_PAGE, "offset": offset,
                }) or {}
                results = data.get("data") or []
                yield from results
                offset += len(results)
                total = (data.get("paging") or {}).get("total")
                # Não para numa página menor que o pedido: o ML pode mandar menos por página que o limite.
                if not results or (total is not None and offset >= int(total)):
                    break

    def get_claim_reason(self, reason_id: str) -> dict:
        """GET /post-purchase/v1/claims/reasons/{id} — explicação do motivo da reclamação."""
        return self._get(f"/post-purchase/v1/claims/reasons/{reason_id}") or {}

    # --- Anúncios (Fase 7) --------------------------------------------------------------
    # Documentação oficial consultada em 11/11/2026:
    #   https://developers.mercadolivre.com.br/pt_br/qualidade-das-publicacoes  GET /item/{id}/performance
    #   https://developers.mercadolivre.com.br/pt_br/produto-sincronizacao-de-publicacoes (título só sem vendas)
    #   https://developers.mercadolivre.com.br/pt_br/descricao-de-produtos

    def get_item_performance(self, item_id: str) -> dict | None:
        """GET /item/{id}/performance — nota de qualidade do anúncio e o que falta melhorar."""
        return self._get(f"/item/{item_id}/performance")

    # --- Precificação ----------------------------------------------------------------
    # Documentação oficial consultada em 26/11/2026:
    #   https://developers.mercadolivre.com.br/pt_br/comissao-por-vender  (Custos por vender)
    #   Com logistic_type + shipping_mode a taxa fixa calculada é a que o ML cobra de fato.

    def get_listing_prices(self, price_cents: int, listing_type_id: str, *, category_id: str | None = None,
                           logistic_type: str | None = None) -> dict | None:
        """GET /sites/MLB/listing_prices — tarifa de venda exata para um preço e tipo de anúncio."""
        data = self._get("/sites/MLB/listing_prices", {
            "price": f"{price_cents / 100:.2f}", "currency_id": "BRL", "listing_type_id": listing_type_id,
            "category_id": category_id, "logistic_type": logistic_type,
            "shipping_mode": "me2" if logistic_type else None,
        })
        # A resposta pode vir como lista, ou lista de listas (consulta filtrada).
        while isinstance(data, list) and data:
            if isinstance(data[0], dict):
                match = [d for d in data if d.get("listing_type_id") == listing_type_id]
                return (match or data)[0]
            data = data[0]
        return data if isinstance(data, dict) else None

    # --- Custo do frete pago pela loja ---------------------------------------------------
    # Documentação oficial consultada (via busca) em 09/12/2026:
    #   https://developers.mercadolivre.com.br/pt-br/custos-de-envio
    #   https://developers.mercadolivre.com.br/pt-br/mercado-envios-custos-e-cotacoes
    #   GET /users/{id}/shipping_options/free?item_id=... → coverage.all_country.list_cost =
    #   frete que o ML cobra da loja por aquele anúncio (com item_id o ML usa o contexto do anúncio).

    def get_free_shipping_cost(self, user_id: int | str, item_id: str) -> dict | None:
        """GET /users/{id}/shipping_options/free — custo do frete do anúncio para a loja."""
        return self._get(f"/users/{user_id}/shipping_options/free", {"item_id": item_id})

    # --- Mercado Ads (Product Ads) -----------------------------------------------------

    def get_ads_advertisers(self) -> list[dict]:
        """Anunciantes de Product Ads da conta. Lista vazia = a loja não tem Product Ads habilitado."""
        data = self._get("/advertising/advertisers", {"product_id": "PADS"}, headers={"Api-Version": "1"})
        return list((data or {}).get("advertisers") or [])

    def iter_ads_campaigns(self, site_id: str, advertiser_id: int | str, date_from: str, date_to: str) -> Iterator[dict]:
        """Campanhas do anunciante com as métricas somadas no período (datas AAAA-MM-DD)."""
        offset = 0
        while offset < ADS_MAX:
            data = self._get(f"/advertising/{site_id}/advertisers/{advertiser_id}/product_ads/campaigns/search",
                             {"limit": ADS_PAGE, "offset": offset, "date_from": date_from, "date_to": date_to,
                              "metrics": ADS_METRICS}, headers={"api-version": "2"}) or {}
            results = data.get("results") or []
            yield from results
            offset += len(results)
            if not results or offset >= int((data.get("paging") or {}).get("total") or 0):
                break

    def get_ads_campaign_daily(self, site_id: str, campaign_id: int | str, date_from: str, date_to: str) -> list[dict]:
        """Métricas dia a dia de uma campanha."""
        data = self._get(f"/advertising/{site_id}/product_ads/campaigns/{campaign_id}",
                         {"date_from": date_from, "date_to": date_to, "metrics": ADS_METRICS,
                          "aggregation_type": "DAILY"}, headers={"api-version": "2"})
        if isinstance(data, dict):  # por garantia: algumas respostas vêm embrulhadas
            data = data.get("results") or []
        return [d for d in data or [] if isinstance(d, dict) and d.get("date")]

    def iter_ads_groups(self, site_id: str, advertiser_id: int | str, date_from: str, date_to: str) -> Iterator[dict]:
        """Anúncios patrocinados (Ad Groups) com métricas do período, os que mais gastaram primeiro."""
        offset = 0
        while offset < ADS_MAX:
            data = self._get(f"/advertising/{site_id}/advertisers/{advertiser_id}/product_ads/ad_groups/search",
                             {"limit": ADS_GROUPS_PAGE, "offset": offset, "date_from": date_from, "date_to": date_to,
                              "sort": "desc", "sort_by": "cost", "metrics": ADS_GROUP_METRICS},
                             headers={"api-version": "2"}) or {}
            results = data.get("results") or []
            yield from results
            offset += len(results)
            if not results or offset >= int((data.get("paging") or {}).get("total") or 0):
                break

    # --- Visitas (conversão visitas → vendas) -----------------------------------------
    # Documentação oficial "Visitas" (texto colado pelo usuário em 03/12/2026; página atualizada
    # em 02/01/2026): https://developers.mercadolivre.com.br/pt-br/recurso-visits
    #   GET /visits/items?ids={item}                      total dos últimos 2 anos ({"MLB…": 552})
    #   GET /items/{item}/visits/time_window?last=N&unit=day   visitas dos últimos N dias (total_visits)
    #   Só 1 anúncio por chamada ("maximum amount of items to query is 1"); janela até 150 dias.

    def get_item_visits_total(self, item_id: str) -> int | None:
        """Visitas acumuladas do anúncio (últimos 2 anos). None se o ML não informar."""
        data = self._get("/visits/items", {"ids": item_id})
        if not isinstance(data, dict) or data.get(item_id) is None:
            return None
        return int(data[item_id] or 0)

    def get_item_visits_last_days(self, item_id: str, days: int) -> int | None:
        """Visitas do anúncio nos últimos `days` dias (até 150)."""
        data = self._get(f"/items/{item_id}/visits/time_window", {"last": min(days, 150), "unit": "day"})
        if not isinstance(data, dict) or data.get("total_visits") is None:
            return None
        return int(data["total_visits"] or 0)

    # --- Promoções (central de promoções) ----------------------------------------------
    # Documentação oficial "Gerenciar promoções" (texto colado pelo usuário em 03/12/2026; página
    # atualizada em 09/06/2026): https://developers.mercadolivre.com.br/pt-br/gerenciar-ofertas
    #   GET /seller-promotions/users/{user}?app_version=v2              campanhas/convites da loja (paging)
    #   GET /seller-promotions/promotions/{id}/items?promotion_type=T&app_version=v2&limit=50
    #       itens da campanha (status candidate/pending/started, price, original_price…);
    #       paginação SÓ com search_after (vem na resposta, menos na última página; vale 5 min).
    # Entrar/sair de campanha é escrita: não fica aqui.

    def iter_seller_promotions(self, user_id: int | str) -> Iterator[dict]:
        offset = 0
        while offset < PROMOTIONS_MAX:
            data = self._get(f"/seller-promotions/users/{user_id}",
                             {"app_version": "v2", "offset": offset, "limit": PROMOTIONS_PAGE}) or {}
            results = data.get("results") or []
            yield from results
            offset += len(results)
            total = (data.get("paging") or {}).get("total")
            if not results or len(results) < PROMOTIONS_PAGE or (total is not None and offset >= int(total)):
                return

    def iter_promotion_items(self, promotion_id: str, promotion_type: str) -> Iterator[dict]:
        search_after, read = None, 0
        while read < PROMOTION_ITEMS_MAX:
            data = self._get(f"/seller-promotions/promotions/{promotion_id}/items",
                             {"promotion_type": promotion_type, "app_version": "v2", "limit": PROMOTIONS_PAGE,
                              "search_after": search_after}) or {}
            results = data.get("results") or []
            yield from results
            read += len(results)
            paging = data.get("paging") if isinstance(data.get("paging"), dict) else {}
            search_after = data.get("searchAfter") or data.get("search_after") or paging.get("searchAfter") \
                or paging.get("search_after")
            if not results or not search_after:
                return
