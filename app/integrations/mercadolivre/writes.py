"""ESCRITA no Mercado Livre — responder perguntas e mensagens pós-venda.

ATENÇÃO: este módulo só pode ser importado pelo ActionGateway
(app/core/actions.py). Um teste automático garante isso. Nenhum agente envia
nada direto: tudo passa pela aprovação e pelo modo simulação do gateway.

Documentação oficial (via busca, 06/11/2026):
https://developers.mercadolivre.com.br/pt-br/gerenciamento-perguntas-respostas
  POST https://api.mercadolibre.com/answers  {"question_id": ..., "text": "..."}

Mensagens pós-venda (documentação oficial consultada em 10/11/2026):
https://developers.mercadolivre.com.br/pt_br/mensagens-post-venda
  POST /messages/packs/{pack}/sellers/{seller}?tag=post_sale
  {"from": {"user_id": vendedor}, "to": {"user_id": AGENTE_MLB}, "text": "..."}
  Desde 02/02/2026, no Brasil o "to" é o ID do Agente de Mensageria do ML (não o
  comprador); até 350 caracteres; sem CRLF nem caracteres de controle; o vendedor
  nunca inicia a conversa. Resposta 202 = mensagem em revisão (pending_review).

Preço (documentação oficial consultada em 11/11/2026):
https://developers.mercadolivre.com.br/pt_br/api-de-precos
  PUT /items/{id} {"price": ...} — o endpoint novo de preços "ainda não está
  disponível". Com automatização de preços ligada, o ML recusa (400) ou ignora o
  preço com um aviso (warning) — tratamos os dois como falha.

Anúncio (documentação oficial consultada em 11/11/2026):
https://developers.mercadolivre.com.br/pt_br/descricao-de-produtos
  PUT /items/{id}/description?api_version=2 {"plain_text": ...} — só texto simples, quebras com \n.
https://developers.mercadolivre.com.br/pt_br/produto-sincronizacao-de-publicacoes
  PUT /items/{id} {"title": ...} — só se o anúncio NÃO tem vendas (sold_quantity = 0).

Situação do anúncio (mesma página, consultada de novo em 30/11/2026, texto colado pelo usuário):
  PUT /items/{id} {"status": "paused"} pausa; {"status": "active"} reativa (minúsculas).

Compatibilidade de autopeças (consultada em 30/11/2026, texto colado pelo usuário):
https://developers.mercadolivre.com.br/pt_br/compatibilidades-itens-e-produtos-de-autopecas
  POST /items/{id}/compatibilities/suggestions/accept — aceita TODAS as sugestões do ML (sem
  corpo); devolve created_compatibilities_count e, às vezes, failed_compatibilities.
  POST /items/{id}/compatibilities {"item_to_copy": {"item_id", "extended_information": true}}
  copia os veículos de outro anúncio (destino sem compatibilidade); com compatibilidade, PUT
  {"create": {"item_to_copy": {...}}} — copia só os que faltam. Até 200 na hora, o resto depois.
  POST /items/{id}/compatibilities {"products_families": [{"domain_id", "creation_source": "DEFAULT",
  "attributes": [{"id": "BRAND", "value_name"}, ...]}]} — adiciona veículos por marca/modelo/ano
  (até 10 famílias e 200 veículos por chamada). Atributos de CARS_AND_VANS (MLB): BRAND, MODEL,
  VEHICLE_YEAR ("Referências de domínios, produtos e atributos para Autopeças", 30/11/2026).
Campanhas tradicionais (DEAL) — doc. "Campanhas tradicionais", texto colado pelo usuário em
03/12/2026: https://developers.mercadolivre.com.br/pt-br/campanhas-tradicionais
  POST /seller-promotions/items/{item}?app_version=v2 {"deal_price", "promotion_id",
  "promotion_type": "DEAL"} entra na campanha; 400 ERROR_CREDIBILITY_DISCOUNTED_PRICE se o preço
  não estiver na faixa sugerida (min_discounted_price..max_discounted_price).
  DELETE /seller-promotions/items/{item}?promotion_type=DEAL&promotion_id=...&app_version=v2 sai.
Campanha com co-participação (MARKETPLACE_CAMPAIGN) — doc. "Campanha com co-participação", colada
em 03/12/2026: https://developers.mercadolivre.com.br/pt-br/campanha-com-co-participacao
  POST /seller-promotions/items/{item}?app_version=v2 {"promotion_id", "promotion_type"} — SEM preço
  (o desconto é o da campanha; o ML paga meli_percent). Para sair: DELETE com promotion_type,
  promotion_id e offer_id. O preço não se muda dentro da campanha (sai, muda, entra de novo).
Desconto individual (PRICE_DISCOUNT) — doc. "Desconto individual" (atualizada em 09/06/2026), texto
colado pelo usuário em 08/12/2026: https://developers.mercadolivre.com.br/pt_br/desconto-individual
  POST /seller-promotions/items/{item}?app_version=v2 {"deal_price", "start_date", "finish_date",
  "promotion_type": "PRICE_DISCOUNT"} (top_deal_price opcional — não usamos). Desconto de 5% a 80%;
  prazo máximo de 14 dias (datas inteiras: começa 00:00 e termina 23:59:59); subir o preço do anúncio
  remove o desconto; exige reputação verde, anúncio ativo, novo e com exposição paga. Erro
  error_credibility_price = desconto pequeno demais para o ML. Remover: DELETE com
  promotion_type=PRICE_DISCOUNT&app_version=v2.
"""

import httpx

from app.integrations.errors import AuthExpired, IntegrationError, TemporaryError
from app.integrations.http import TokenProvider

import re

ANSWERS_URL = "https://api.mercadolibre.com/answers"
MESSAGES_URL = "https://api.mercadolibre.com/messages/packs/{pack}/sellers/{seller}"
ITEM_URL = "https://api.mercadolibre.com/items/{item}"
DESCRIPTION_URL = "https://api.mercadolibre.com/items/{item}/description"
PROMOTION_ITEM_URL = "https://api.mercadolibre.com/seller-promotions/items/{item}"
MAX_DESCRIPTION_CHARS = 5000
MAX_TITLE_CHARS = 60
# Emojis e símbolos fora do plano básico, e < > (o ML recusa como "caractere inválido").
_DESCRIPTION_FORBIDDEN = re.compile(r"[\U00010000-\U0010FFFF<>\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")


def clean_listing_text(text: str) -> str:
    """Texto simples aceito na descrição/título: sem emojis, sem < >, sem caracteres de controle."""
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    return _DESCRIPTION_FORBIDDEN.sub("", text).strip()
MAX_ANSWER_CHARS = 2000
MAX_MESSAGE_CHARS = 350
MLB_MESSAGING_AGENT_ID = "3037675074"  # tabela "IDs dos Agentes por país" da documentação
_FORBIDDEN = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\ufdd0-\ufdef]")


def clean_message(text: str) -> str:
    """Deixa o texto no formato aceito: sem CRLF e sem caracteres de controle."""
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    return _FORBIDDEN.sub("", text).strip()


class MLWriter:
    def __init__(self, token_provider: TokenProvider, http: httpx.Client | None = None) -> None:
        self._tokens = token_provider
        self._http = http or httpx.Client(timeout=httpx.Timeout(30.0))
        self._owns_http = http is None

    def __enter__(self) -> "MLWriter":
        return self

    def __exit__(self, *_exc) -> None:
        if self._owns_http:
            self._http.close()

    def answer_question(self, question_id: str, text: str) -> dict:
        """Publica a resposta. Não tenta de novo sozinho (para nunca responder duas vezes)."""
        text = text.strip()
        if not text:
            raise IntegrationError("A resposta está vazia.")
        if len(text) > MAX_ANSWER_CHARS:
            raise IntegrationError(f"A resposta passa de {MAX_ANSWER_CHARS} caracteres.")
        body = {"question_id": int(question_id), "text": text}
        try:
            response = self._send(body, self._tokens.get_token())
            if response.status_code == 401:
                response = self._send(body, self._tokens.get_token(force_refresh=True))
        except httpx.HTTPError as exc:
            raise TemporaryError("Sem conexão com o Mercado Livre. A resposta NÃO foi enviada.") from exc
        if response.status_code in (200, 201):
            return response.json() if response.content else {}
        if response.status_code == 401:
            raise AuthExpired("O Mercado Livre recusou o acesso. Conecte de novo e reenvie.")
        detail = _error_text(response)
        if response.status_code >= 500:
            raise TemporaryError(f"O Mercado Livre está instável (erro {response.status_code}). Tente de novo.")
        raise IntegrationError(f"O Mercado Livre recusou a resposta: {detail}")

    def send_message(self, pack_id: str, seller_id: str, text: str, max_chars: int = MAX_MESSAGE_CHARS) -> dict:
        """Envia a mensagem pós-venda. Não tenta de novo sozinho (para nunca mandar duas vezes)."""
        text = clean_message(text)
        if not text:
            raise IntegrationError("A mensagem está vazia.")
        if len(text) > max_chars:
            raise IntegrationError(f"A mensagem passa de {max_chars} caracteres (limite do Mercado Livre).")
        url = MESSAGES_URL.format(pack=pack_id, seller=seller_id)
        body = {"from": {"user_id": str(seller_id)}, "to": {"user_id": MLB_MESSAGING_AGENT_ID}, "text": text}
        try:
            response = self._send(body, self._tokens.get_token(), url=url)
            if response.status_code == 401:
                response = self._send(body, self._tokens.get_token(force_refresh=True), url=url)
        except httpx.HTTPError as exc:
            raise TemporaryError("Sem conexão com o Mercado Livre. A mensagem NÃO foi enviada.") from exc
        if response.status_code in (200, 201, 202):
            return response.json() if response.content else {}
        if response.status_code == 401:
            raise AuthExpired("O Mercado Livre recusou o acesso. Conecte de novo e reenvie.")
        if response.status_code >= 500:
            raise TemporaryError(f"O Mercado Livre está instável (erro {response.status_code}). Tente de novo.")
        raise IntegrationError(f"O Mercado Livre recusou a mensagem: {_error_text(response)}")

    def update_price(self, item_id: str, price_cents: int) -> dict:
        """Muda o preço do anúncio. Não tenta de novo sozinho."""
        if price_cents < 100:
            raise IntegrationError("Preço inválido.")
        url = ITEM_URL.format(item=item_id)
        body = {"price": round(price_cents / 100, 2)}
        try:
            response = self._put(url, body, self._tokens.get_token())
            if response.status_code == 401:
                response = self._put(url, body, self._tokens.get_token(force_refresh=True))
        except httpx.HTTPError as exc:
            raise TemporaryError("Sem conexão com o Mercado Livre. O preço NÃO foi alterado.") from exc
        if response.status_code == 401:
            raise AuthExpired("O Mercado Livre recusou o acesso. Conecte de novo e tente outra vez.")
        if response.status_code >= 500:
            raise TemporaryError(f"O Mercado Livre está instável (erro {response.status_code}). Tente de novo.")
        if response.status_code != 200:
            raise IntegrationError(f"O Mercado Livre recusou o novo preço: {_error_text(response)}")
        data = response.json() if response.content else {}
        if not isinstance(data, dict):
            data = {}
        # O campo "price" da resposta de /items não prova nada: o ML respondeu com o preço novo sem gravá-lo
        # (relato do dono em 08/12/2026, com aviso "shipping.lost_me1_by_user"), e a doc. "Preços de
        # produtos" (atualizada em 14/10/2026, colada pelo dono em 08/12/2026) diz que esse campo será
        # descontinuado. Confere no preço "standard" de GET /items/{id}/prices.
        standard = self._standard_price_cents(item_id)
        if standard == price_cents:
            return data
        warnings = data.get("warnings")
        now = f" O anúncio continua em R$ {standard / 100:.2f}.".replace(".", ",", 1) if standard else ""
        detail = f" Aviso do ML: {str(warnings)[:300]}" if warnings else ""
        raise IntegrationError(f"O Mercado Livre não aplicou o preço.{now}{detail}")

    def _standard_price_cents(self, item_id: str) -> int | None:
        """Preço "standard" (sem promoção) do anúncio, lido de GET /items/{id}/prices (só leitura)."""
        url = ITEM_URL.format(item=item_id) + "/prices"
        try:
            response = self._http.get(url, headers={"Authorization": f"Bearer {self._tokens.get_token()}",
                                                    "Accept": "application/json"})
        except httpx.HTTPError as exc:
            raise IntegrationError("Não deu para confirmar o preço no Mercado Livre. Confira o anúncio.") from exc
        if response.status_code != 200:
            raise IntegrationError("Não deu para confirmar o preço no Mercado Livre. Confira o anúncio.")
        prices = (response.json() or {}).get("prices") or []
        standard = [p for p in prices if p.get("type") == "standard" and p.get("amount") is not None]
        plain = [p for p in standard if not (p.get("conditions") or {}).get("context_restrictions")
                 or "channel_marketplace" in p["conditions"]["context_restrictions"]]
        chosen = (plain or standard)[:1]
        return round(float(chosen[0]["amount"]) * 100) if chosen else None

    def update_description(self, item_id: str, text: str) -> None:
        """Troca a descrição do anúncio (texto simples)."""
        text = clean_listing_text(text)
        if not text or len(text) > MAX_DESCRIPTION_CHARS:
            raise IntegrationError(f"A descrição precisa ter de 1 a {MAX_DESCRIPTION_CHARS} caracteres.")
        response = self._put_checked(DESCRIPTION_URL.format(item=item_id) + "?api_version=2",
                                     {"plain_text": text}, "a descrição")
        if response.status_code not in (200, 201):
            raise IntegrationError(f"O Mercado Livre recusou a descrição: {_error_text(response)}")

    def update_title(self, item_id: str, title: str) -> None:
        """Troca o título (o chamador já conferiu que o anúncio não tem vendas)."""
        title = " ".join(clean_listing_text(title).split())
        if not title or len(title) > MAX_TITLE_CHARS:
            raise IntegrationError(f"O título precisa ter de 1 a {MAX_TITLE_CHARS} caracteres.")
        response = self._put_checked(ITEM_URL.format(item=item_id), {"title": title}, "o título")
        if response.status_code != 200:
            raise IntegrationError(f"O Mercado Livre recusou o título: {_error_text(response)}")
        data = response.json() if response.content else {}
        if isinstance(data, dict) and data.get("warnings"):
            raise IntegrationError(f"O Mercado Livre não aplicou o título: {str(data['warnings'])[:200]}")

    def update_status(self, item_id: str, status: str) -> None:
        """Pausa ("paused") ou reativa ("active") o anúncio."""
        if status not in ("paused", "active"):
            raise IntegrationError("Situação inválida.")
        response = self._put_checked(ITEM_URL.format(item=item_id), {"status": status}, "a situação do anúncio")
        if response.status_code != 200:
            raise IntegrationError(f"O Mercado Livre recusou a mudança: {_error_text(response)}")

    def accept_compat_suggestions(self, item_id: str) -> dict:
        """Aceita todas as sugestões de veículos do Mercado Livre para o anúncio."""
        response = self._compat_call("POST", f"{ITEM_URL.format(item=item_id)}/compatibilities/suggestions/accept", None)
        if response.status_code != 200:
            raise IntegrationError(f"O Mercado Livre recusou as sugestões: {_error_text(response)}")
        return response.json() if response.content else {}

    def copy_compatibilities(self, item_id: str, from_item_id: str, *, has_existing: bool) -> None:
        """Copia os veículos (com notas e posições) de outro anúncio para este."""
        copy = {"item_to_copy": {"item_id": from_item_id, "extended_information": True}}
        url = f"{ITEM_URL.format(item=item_id)}/compatibilities"
        response = self._compat_call("PUT", url, {"create": copy}) if has_existing else \
            self._compat_call("POST", url, copy)
        if response.status_code not in (200, 201):
            raise IntegrationError(f"O Mercado Livre recusou a cópia da compatibilidade: {_error_text(response)}")

    def add_compat_families(self, item_id: str, families: list[dict]) -> int:
        """Adiciona veículos por família (marca/modelo/ano). Devolve quantos o ML criou."""
        body = {"products_families": [{**f, "creation_source": "DEFAULT"} for f in families[:10]]}
        response = self._compat_call("POST", f"{ITEM_URL.format(item=item_id)}/compatibilities", body)
        if response.status_code not in (200, 201):
            raise IntegrationError(f"O Mercado Livre recusou os veículos: {_error_text(response)}")
        data = response.json() if response.content else {}
        return int(data.get("created_compatibilities_count") or 0) if isinstance(data, dict) else 0

    def join_deal(self, item_id: str, promotion_id: str, price_cents: int) -> dict:
        """Coloca o anúncio numa campanha tradicional (DEAL) com o preço informado."""
        body = {"deal_price": round(price_cents / 100, 2), "promotion_id": promotion_id, "promotion_type": "DEAL"}
        response = self._compat_call("POST", PROMOTION_ITEM_URL.format(item=item_id) + "?app_version=v2", body)
        if response.status_code not in (200, 201):
            if "CREDIBILITY" in response.text:
                raise IntegrationError("O Mercado Livre não aceitou o preço: fora da faixa de desconto da campanha.")
            raise IntegrationError(f"O Mercado Livre não colocou na campanha: {_error_text(response)}")
        return response.json() if response.content else {}

    def create_price_discount(self, item_id: str, price_cents: int, start: str, finish: str) -> dict:
        """Cria o desconto individual (PRICE_DISCOUNT) do anúncio; datas no formato AAAA-MM-DD."""
        body = {"deal_price": round(price_cents / 100, 2), "start_date": f"{start}T00:00:00",
                "finish_date": f"{finish}T00:00:00", "promotion_type": "PRICE_DISCOUNT"}
        response = self._compat_call("POST", PROMOTION_ITEM_URL.format(item=item_id) + "?app_version=v2", body)
        if response.status_code not in (200, 201):
            text = response.text.lower()
            if "credibility" in text:
                # Na prática (10/12/2026): o ML compara com o histórico do anúncio. Se o preço com desconto
                # não fica abaixo do menor preço recente (ex.: preço baixado dias antes), ele recusa.
                raise IntegrationError("O Mercado Livre não aceitou o desconto (preço \"não crível\"): o preço com "
                                       "desconto precisa ficar abaixo do menor preço que o anúncio teve nos últimos "
                                       "dias. Esse anúncio fica sem desconto por enquanto.")
            if "not_in_range" in text:
                raise IntegrationError("O Mercado Livre só aceita desconto entre 5% e 80%.")
            raise IntegrationError(f"O Mercado Livre não criou o desconto: {_error_text(response)}")
        return response.json() if response.content else {}

    def join_co_funded(self, item_id: str, promotion_id: str) -> dict:
        """Coloca o anúncio numa campanha com co-participação (o desconto é o da campanha)."""
        body = {"promotion_id": promotion_id, "promotion_type": "MARKETPLACE_CAMPAIGN"}
        response = self._compat_call("POST", PROMOTION_ITEM_URL.format(item=item_id) + "?app_version=v2", body)
        if response.status_code not in (200, 201):
            raise IntegrationError(f"O Mercado Livre não colocou na campanha: {_error_text(response)}")
        return response.json() if response.content else {}

    def leave_promotion(self, item_id: str, promotion_id: str, promotion_type: str = "DEAL",
                        offer_id: str | None = None) -> None:
        """Tira o anúncio da campanha (volta ao preço normal)."""
        params = httpx.QueryParams({"promotion_type": promotion_type, "promotion_id": promotion_id,
                                    **({"offer_id": offer_id} if offer_id else {}), "app_version": "v2"})
        url = PROMOTION_ITEM_URL.format(item=item_id) + "?" + str(params)
        response = self._compat_call("DELETE", url, None)
        if response.status_code not in (200, 204):
            raise IntegrationError(f"O Mercado Livre não tirou da campanha: {_error_text(response)}")

    def _compat_call(self, method: str, url: str, body: dict | None) -> httpx.Response:
        def call(token: str) -> httpx.Response:
            headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
            if body is None:
                return self._http.request(method, url, headers=headers)
            return self._http.request(method, url, json=body, headers={**headers, "Content-Type": "application/json"})
        try:
            response = call(self._tokens.get_token())
            if response.status_code == 401:
                response = call(self._tokens.get_token(force_refresh=True))
        except httpx.HTTPError as exc:
            raise TemporaryError("Sem conexão com o Mercado Livre. Nada foi alterado.") from exc
        if response.status_code == 401:
            raise AuthExpired("O Mercado Livre recusou o acesso. Conecte de novo e tente outra vez.")
        if response.status_code >= 500:
            raise TemporaryError(f"O Mercado Livre está instável (erro {response.status_code}). Tente de novo.")
        return response

    def _put_checked(self, url: str, body: dict, what: str) -> httpx.Response:
        try:
            response = self._put(url, body, self._tokens.get_token())
            if response.status_code == 401:
                response = self._put(url, body, self._tokens.get_token(force_refresh=True))
        except httpx.HTTPError as exc:
            raise TemporaryError(f"Sem conexão com o Mercado Livre. {what.capitalize()} NÃO foi alterado.") from exc
        if response.status_code == 401:
            raise AuthExpired("O Mercado Livre recusou o acesso. Conecte de novo e tente outra vez.")
        if response.status_code >= 500:
            raise TemporaryError(f"O Mercado Livre está instável (erro {response.status_code}). Tente de novo.")
        return response

    def _put(self, url: str, body: dict, token: str) -> httpx.Response:
        return self._http.put(url, json=body, headers={
            "Authorization": f"Bearer {token}", "Content-Type": "application/json", "Accept": "application/json"})

    def _send(self, body: dict, token: str, url: str = ANSWERS_URL) -> httpx.Response:
        params = {"tag": "post_sale"} if url != ANSWERS_URL else None
        return self._http.post(url, json=body, params=params, headers={
            "Authorization": f"Bearer {token}", "Content-Type": "application/json", "Accept": "application/json"})


def _error_text(response: httpx.Response) -> str:
    try:
        data = response.json()
    except ValueError:
        return response.text[:200]
    if isinstance(data, dict):
        return str(data.get("message") or data.get("error") or data)[:200]
    return str(data)[:200]
