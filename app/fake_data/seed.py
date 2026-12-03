"""Dados de simulação (modo DRY_RUN).

Gera uma loja fictícia com produtos, pedidos de hoje e dos últimos dias,
perguntas, alertas e execuções dos agentes, para testar e apresentar o
painel sem tocar em nenhuma conta real.

Proteções:
- só roda com DRY_RUN=true;
- recusa rodar se existir alguma conta real conectada (com token);
- só apaga registros marcados como `is_demo`.
"""

import random
from datetime import datetime, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.agents.registry import ensure_agents
from app.config import get_settings
from app.core import audit
from app.core.timeutil import local_day_bounds_utc, local_today, utcnow
from app.models import (
    Action,
    Agent,
    AgentRun,
    AiUsage,
    Alert,
    Claim,
    Conversation,
    ConversationMessage,
    IntegrationAccount,
    ListingQuality,
    Order,
    OrderItem,
    Payment,
    PriceReference,
    Product,
    ProductInsight,
    ProductReview,
    Promotion,
    PromotionItem,
    CompetitorWatch,
    CatalogCompetition,
    FullStock,
    Question,
    StockSnapshot,
)
from app.models.enums import (
    ActionType,
    ConversationStatus,
    AlertSeverity,
    Channel,
    IntegrationStatus,
    KanbanStatus,
    Provider,
    QuestionStatus,
)
from app.services.store_settings import get_setting, set_setting

# Alíquota usada só na simulação (a real vem da contabilidade).
DEMO_TAX_RATE_PCT = 12.0


class SeedRefused(RuntimeError):
    """A simulação não pode ser carregada nas condições atuais."""


# (sku, nome, custo, preço) — valores em reais, todos fictícios.
_PRODUCTS = [
    ("CAN-TER-500", "Caneca Térmica Inox 500ml", 21.90, 69.90),
    ("GAR-TER-1L", "Garrafa Térmica 1L com Alça", 34.50, 99.90),
    ("POT-VID-KIT5", "Kit 5 Potes de Vidro Herméticos", 42.00, 119.90),
    ("POT-PLA-KIT10", "Kit 10 Potes Plásticos Empilháveis", 38.00, 44.90),  # dá prejuízo
    ("TAB-BAM-3", "Kit 3 Tábuas de Bambu", 29.00, 89.90),
    ("ORG-GAV-6", "Organizador de Gaveta 6 Divisórias", 11.50, 39.90),
    ("ESC-SIL-3", "Kit 3 Espátulas de Silicone", 9.80, 34.90),
    ("COA-INO-24", "Coador de Café Inox 24cm", 14.00, 49.90),
    ("POR-TEM-6", "Porta-Temperos Giratório 6 Potes", 33.00, 94.90),
    ("ESC-PRA-4", "Escorredor de Pratos Inox Dobrável", 58.00, 159.90),
    ("LUM-LED-USB", "Luminária LED de Mesa Recarregável", 27.00, 79.90),
    ("CAB-ORG-10", "Kit 10 Cabides de Veludo", 16.00, 49.90),
    ("SAC-VAC-6", "Kit 6 Sacos a Vácuo para Roupas", 24.00, 69.90),
    ("TAP-BAN-ANT", "Tapete de Banheiro Antiderrapante", 18.00, 54.90),
    ("ESP-BAN-INO", "Espelho de Banheiro com LED", 89.00, 229.90),
    ("FOR-MIC-3", "Kit 3 Formas de Silicone para Air Fryer", 12.00, 39.90),
    ("JAR-VID-1L", "Jarra de Vidro 1L com Tampa", 19.00, 59.90),
    ("PAN-ANT-20", "Frigideira Antiaderente 20cm", 31.00, 89.90),
]

_FIRST_NAMES = ["Ana", "Bruno", "Carla", "Diego", "Elisa", "Fábio", "Gabriela", "Heitor", "Isabela",
                "João", "Karina", "Lucas", "Mariana", "Nicolas", "Olívia", "Paulo", "Renata", "Sérgio",
                "Tatiane", "Vitor"]
_LAST_INITIALS = "ABCDFGLMNOPRSTV"

_QUESTIONS = [
    ("Serve para bebida gelada também?", "Sim! Mantém gelado por até 12 horas e quente por até 6 horas."),
    ("Qual o prazo de envio para o RJ?", "Postamos em até 1 dia útil após o pagamento. O prazo de entrega aparece no anúncio ao informar seu CEP."),
    ("Pode ir na lava-louças?", "Pode sim, recomendamos a parte de cima da lava-louças."),
    ("Tem na cor preta?", "No momento temos as cores disponíveis no anúncio. A preta está esgotada."),
    ("Vem com nota fiscal?", "Sim, todos os pedidos acompanham nota fiscal."),
    ("Qual o tamanho exato?", "As medidas estão na ficha técnica do anúncio."),
    ("Tem garantia?", "Sim, 90 dias contra defeitos de fabricação."),
    ("Faz desconto para 3 unidades?", None),  # negociação: vai para humano
    ("É BPA free?", "Sim, o material é livre de BPA."),
    ("Chega antes do Natal?", "Postamos em até 1 dia útil. Informe seu CEP no anúncio para ver o prazo exato."),
]


def _assert_safe_to_seed(db: Session) -> None:
    if not get_settings().dry_run:
        raise SeedRefused("Os dados de simulação só podem ser carregados com DRY_RUN=true.")
    real_connected = db.scalar(
        select(func.count()).select_from(IntegrationAccount).where(
            IntegrationAccount.is_demo.is_(False),
            IntegrationAccount.access_token_enc.is_not(None),
        )
    )
    if real_connected:
        raise SeedRefused("Existe conta real conectada. A simulação não será carregada por segurança.")


def clear_demo(db: Session, *, pause_agents: bool = False) -> None:
    """Apaga somente o que foi criado pela simulação.

    pause_agents: usado ao conectar uma conta real — os agentes voltam a
    "Pausado" (na simulação eles aparecem ativos só para demonstração). Só pausa
    quando a loja fictícia ainda existia (a PRIMEIRA conexão): "Conectar de novo"
    depois não mexe nos agentes que a pessoa ligou.
    """
    had_demo = db.scalar(select(IntegrationAccount.id).where(IntegrationAccount.is_demo.is_(True)).limit(1)) \
        is not None
    demo_question_ids = [str(i) for i in db.scalars(select(Question.id).where(Question.is_demo.is_(True)))]
    if demo_question_ids:
        db.execute(delete(Action).where(Action.target_type == "pergunta", Action.target_id.in_(demo_question_ids)))
    demo_conversation_ids = list(db.scalars(select(Conversation.id).where(Conversation.is_demo.is_(True))))
    if demo_conversation_ids:
        db.execute(delete(Action).where(Action.target_type == "conversa",
                                        Action.target_id.in_([str(i) for i in demo_conversation_ids])))
        db.execute(delete(ConversationMessage).where(ConversationMessage.conversation_id.in_(demo_conversation_ids)))
        db.execute(delete(Conversation).where(Conversation.id.in_(demo_conversation_ids)))
    db.execute(delete(Claim).where(Claim.is_demo.is_(True)))
    db.execute(delete(Payment).where(Payment.is_demo.is_(True)))
    demo_price_ids = [str(i) for i in db.scalars(select(PriceReference.id).where(PriceReference.is_demo.is_(True)))]
    if demo_price_ids:
        db.execute(delete(Action).where(Action.target_type == "anuncio", Action.target_id.in_(demo_price_ids)))
    db.execute(delete(PriceReference).where(PriceReference.is_demo.is_(True)))
    db.execute(delete(ProductReview).where(ProductReview.is_demo.is_(True)))
    demo_quality_ids = [str(i) for i in db.scalars(select(ListingQuality.id).where(ListingQuality.is_demo.is_(True)))]
    if demo_quality_ids:
        db.execute(delete(Action).where(Action.target_type == "anuncio_texto", Action.target_id.in_(demo_quality_ids)))
    db.execute(delete(ListingQuality).where(ListingQuality.is_demo.is_(True)))
    db.execute(delete(ProductInsight).where(ProductInsight.is_demo.is_(True)))
    demo_order_ids = select(Order.id).where(Order.is_demo.is_(True))
    db.execute(delete(OrderItem).where(OrderItem.order_id.in_(demo_order_ids)))
    db.execute(delete(Order).where(Order.is_demo.is_(True)))
    demo_product_ids = select(Product.id).where(Product.is_demo.is_(True))
    db.execute(delete(StockSnapshot).where(StockSnapshot.product_id.in_(demo_product_ids)))
    db.execute(delete(Product).where(Product.is_demo.is_(True)))
    for model in (Question, Alert, AgentRun, AiUsage, IntegrationAccount, Promotion, PromotionItem,
                  CompetitorWatch, CatalogCompetition, FullStock):
        db.execute(delete(model).where(model.is_demo.is_(True)))
    if pause_agents and had_demo:
        for agent in db.scalars(select(Agent)):
            agent.enabled = False
        # A alíquota de exemplo da simulação não vale para a loja real.
        if get_setting(db, "tax_rate_is_demo"):
            set_setting(db, "tax_rate_pct", 0.0)
            set_setting(db, "tax_rate_is_demo", False)


def _cents(reais: float) -> int:
    return round(reais * 100)


_DEMO_STATES = ["SP", "MG", "BA", "RJ", "PR", "PE", "GO", "RS", "SC", "CE", "PA", "ES", "MA", "MT", "DF", "AM"]
_DEMO_STATE_WEIGHTS = [26, 14, 11, 9, 6, 6, 5, 5, 4, 4, 3, 2, 2, 1, 1, 1]


def _short_name(rng: random.Random) -> str:
    return f"{rng.choice(_FIRST_NAMES)} {rng.choice(_LAST_INITIALS)}."


def _fees(channel: str, revenue_cents: int, rng: random.Random) -> tuple[int, int]:
    """Taxa do marketplace e frete pago pela loja (valores aproximados e fictícios)."""
    if channel == Channel.ML:
        fee = round(revenue_cents * 0.14) + (675 if revenue_cents < 7900 else 0)
        shipping = rng.choice([1990, 2290, 2490]) if revenue_cents >= 7900 else 0
    else:
        fee = round(revenue_cents * 0.20) + 400
        shipping = 0
    return fee, shipping


def seed_demo(db: Session, *, now: datetime | None = None, rng_seed: int | None = None) -> dict[str, int]:
    """Recria todos os dados de simulação. Retorna um resumo do que foi criado."""
    _assert_safe_to_seed(db)
    ensure_agents(db)
    now = now or utcnow()
    today = local_today()
    rng = random.Random(rng_seed if rng_seed is not None else today.toordinal())

    clear_demo(db)
    db.flush()

    # --- Contas conectadas (fictícias) -----------------------------------
    db.add_all([
        IntegrationAccount(provider=Provider.ML, account_name="Loja Exemplo (ML)", external_id="demo-ml",
                           status=IntegrationStatus.OK, last_ok_at=now, is_demo=True,
                           extra={"reputation_label": "MercadoLíder Gold", "reputation_color": "verde",
                                  "reputation_metrics": {"reclamacoes": 0.8, "atrasos": 3.1, "cancelamentos": 1.3,
                                                         "periodo": "60 days", "vendas": 1180}}),
        IntegrationAccount(provider=Provider.SHOPEE, account_name="Loja Exemplo (Shopee)", external_id="demo-shopee",
                           status=IntegrationStatus.OK, last_ok_at=now, is_demo=True,
                           extra={"rating": 4.8, "performance_level": 4, "performance_label": "Excelente",
                                  "performance_metrics": {
                                      "1": {"nome": "Pedidos não concluídos", "atual": 2.1, "meta": 10,
                                            "comparador": "<", "unidade": 2},
                                      "3": {"nome": "Envio com atraso", "atual": 4.5, "meta": 10,
                                            "comparador": "<", "unidade": 2},
                                      "25": {"nome": "Taxa de resposta do chat", "atual": 72, "meta": 70,
                                             "comparador": ">=", "unidade": 2}}}),
        IntegrationAccount(provider=Provider.OLIST, account_name="Olist ERP (exemplo)", external_id="demo-olist",
                           status=IntegrationStatus.OK, last_ok_at=now, is_demo=True),
    ])

    if not get_setting(db, "tax_rate_pct"):
        set_setting(db, "tax_rate_pct", DEMO_TAX_RATE_PCT)
        set_setting(db, "tax_rate_is_demo", True)

    # --- Produtos e estoque -----------------------------------------------
    products: list[Product] = []
    for sku, name, cost, price in _PRODUCTS:
        product = Product(sku=sku, name=name, cost_cents=_cents(cost), price_cents=_cents(price),
                          olist_id=f"demo-{sku}", is_demo=True,
                          specs={"Material": "Ver anúncio", "Garantia": "90 dias"})
        products.append(product)
    db.add_all(products)
    db.flush()
    low_stock = {"CAN-TER-500": 4, "SAC-VAC-6": 2}
    for product in products:
        qty = low_stock.get(product.sku, rng.randint(15, 140))
        db.add(StockSnapshot(product_id=product.id, quantity=qty, reserved=rng.randint(0, 3), captured_at=now))

    # --- Pedidos: hoje e últimos 7 dias -------------------------------------
    order_counter = 0

    def make_order(ordered_at: datetime, kanban: str, problem: str | None = None,
                   channel: str | None = None, only: Product | None = None) -> Order:
        nonlocal order_counter
        order_counter += 1
        channel = channel or rng.choices([Channel.ML, Channel.SHOPEE], weights=[60, 40])[0]
        order = Order(channel=channel,
                      external_id=f"{'2000' if channel == Channel.ML else '24'}{9000000 + order_counter}",
                      olist_id=f"demo-{order_counter}", customer_short_name=_short_name(rng),
                      kanban_status=kanban, problem_note=problem, ordered_at=ordered_at, fees_known=True, is_demo=True)
        # Estado de entrega fictício (sorteio à parte, para não mudar o resto da simulação).
        order.state_uf = random.Random(order_counter).choices(_DEMO_STATES, weights=_DEMO_STATE_WEIGHTS)[0]
        chosen = [only] if only else rng.sample(products, k=rng.choices([1, 2], weights=[80, 20])[0])
        for product in chosen:
            qty = rng.choices([1, 2, 3], weights=[75, 20, 5])[0]
            order.items.append(OrderItem(product_id=product.id, sku=product.sku, title=product.name,
                                         quantity=qty, unit_price_cents=product.price_cents))
        order.items_total_cents = sum(i.quantity * i.unit_price_cents for i in order.items)
        order.marketplace_fee_cents, order.shipping_cost_cents = _fees(channel, order.items_total_cents, rng)
        db.add(order)
        return order

    day_start, _ = local_day_bounds_utc(today)
    elapsed = max((now - day_start).total_seconds(), 60)
    # Quantidade de pedidos proporcional ao horário (como numa loja real).
    today_count = max(6, round(30 * elapsed / 86400))
    for i in range(today_count):
        ordered_at = day_start + timedelta(seconds=elapsed * (i + rng.random()) / today_count)
        age_hours = (now - ordered_at).total_seconds() / 3600
        if age_hours > 6:
            kanban = rng.choices([KanbanStatus.SHIPPED, KanbanStatus.PACKED], weights=[80, 20])[0]
        elif age_hours > 2:
            kanban = rng.choices([KanbanStatus.PACKED, KanbanStatus.TO_PICK], weights=[50, 50])[0]
        else:
            kanban = KanbanStatus.TO_PICK
        make_order(ordered_at, kanban)
    # Dois pedidos com problema, para a demonstração.
    make_order(day_start + timedelta(seconds=elapsed * 0.3), KanbanStatus.PROBLEM, "Pronto para envio sem NF-e")
    make_order(day_start + timedelta(seconds=elapsed * 0.5), KanbanStatus.PROBLEM, "Endereço incompleto")
    # Uma venda com prejuízo (produto barato demais na Shopee), coerente com o alerta.
    loss_product = next(p for p in products if p.sku == "POT-PLA-KIT10")
    make_order(day_start + timedelta(seconds=elapsed * 0.7), KanbanStatus.PACKED,
               channel=Channel.SHOPEE, only=loss_product)
    today_count += 3

    for days_ago in range(1, 8):
        start, _ = local_day_bounds_utc(today - timedelta(days=days_ago))
        for _ in range(rng.randint(20, 34)):
            make_order(start + timedelta(minutes=rng.randint(0, 24 * 60 - 1)), KanbanStatus.SHIPPED)

    # --- Perguntas ------------------------------------------------------------
    statuses_today = ([QuestionStatus.ANSWERED] * 11 + [QuestionStatus.PROPOSED] * 2
                      + [QuestionStatus.HUMAN, QuestionStatus.NEW])
    for i, status in enumerate(statuses_today):
        # Perguntas comuns (com resposta); a de desconto só para "precisa de você".
        text, answer = rng.choice([qa for qa in _QUESTIONS if qa[1]])
        if status == QuestionStatus.HUMAN:
            text, answer = _QUESTIONS[7]
        product = rng.choice(products)
        asked = day_start + timedelta(seconds=elapsed * (i + rng.random()) / len(statuses_today))
        db.add(Question(channel=rng.choice([Channel.ML, Channel.SHOPEE]), external_id=f"demo-q-{i}",
                        listing_external_id=f"demo-{product.sku}", listing_title=product.name,
                        text=text, asked_at=asked, status=status,
                        answer_text=answer if status == QuestionStatus.ANSWERED else None,
                        answered_at=asked + timedelta(minutes=rng.randint(2, 25))
                        if status == QuestionStatus.ANSWERED else None,
                        is_demo=True))

    db.flush()
    # Sugestões do agente para as perguntas na fila (para demonstrar a aprovação).
    for question in db.scalars(select(Question).where(
            Question.is_demo.is_(True), Question.status.in_([QuestionStatus.PROPOSED, QuestionStatus.HUMAN]))):
        human = question.status == QuestionStatus.HUMAN
        suggestion = "" if human else next((a for t, a in _QUESTIONS if t == question.text and a), "")
        db.add(Action(agent_slug="perguntas", type=ActionType.ANSWER_QUESTION, channel=question.channel,
                      target_type="pergunta", target_id=str(question.id),
                      payload={"text": suggestion}, original_payload={"text": suggestion},
                      confidence="baixa" if human else "alta", topic="negociacao" if human else "produto",
                      reason="Pedido de desconto ou negociação: precisa de uma pessoa." if human else
                      "A resposta está na ficha do produto.", needs_human=human, dry_run=True))

    # --- Recebimentos: o Mercado Pago libera ~28 dias depois da venda ----------
    for order in db.scalars(select(Order).where(Order.is_demo.is_(True), Order.channel == Channel.ML)):
        release = order.ordered_at + timedelta(days=28)
        # Valor recebido = preço − taxa − frete (como no "detalhe da venda" do Mercado Livre).
        order.net_received_cents = order.items_total_cents - order.marketplace_fee_cents - order.shipping_cost_cents
        db.add(Payment(channel=Channel.ML, payment_id=f"demo-pay-{order.id}", order_ref=order.external_id,
                       status="approved", amount_cents=order.items_total_cents,
                       net_cents=order.net_received_cents, approved_at=order.ordered_at,
                       release_date=release, release_status="released" if release < now else "pending",
                       checked_at=now, is_demo=True))
    # Vendas mais antigas (sem pedido fictício) para a previsão mostrar as próximas semanas.
    for days_ago in range(8, 35):
        sold = now - timedelta(days=days_ago)
        release = sold + timedelta(days=28)
        for k in range(rng.randint(8, 20)):
            amount = _cents(rng.uniform(40, 160))
            db.add(Payment(channel=Channel.ML, payment_id=f"demo-pay-old-{days_ago}-{k}", order_ref="demo",
                           status="approved", amount_cents=amount, net_cents=round(amount * 0.74),
                           approved_at=sold, release_date=release,
                           release_status="released" if release < now else "pending", checked_at=now, is_demo=True))

    # --- Preços: referências do Mercado Livre e análise do agente ---------------
    demo_prices = [
        # (produto, preço atual, sugerido, taxa, frete, situação, veredito, preço proposto, lucro no sugerido, nota)
        (products[0], 6800, 6162, 739, 915, "with_benchmark_highest", "baixar", 6162, 894,
         "A concorrência vende a R$ 61,62. Nesse preço o lucro fica em R$ 8,94 (15%)."),
        (products[1], 11000, 9780, 1663, 3245, "with_benchmark_high", "abaixo_do_custo", None, -906,
         "A concorrência vende a R$ 97,80: nesse preço você teria prejuízo de R$ 9,06 por venda."),
        (products[2], 5500, 6200, 744, 900, "no_benchmark_lowest", "subir", 6200, 1650,
         "Você está abaixo da concorrência (R$ 62,00). Subindo, ganha cerca de R$ 5,70 a mais por venda."),
    ]
    for i, (prod, current, sug, fee, ship, status, verdict, proposed, profit, note) in enumerate(demo_prices):
        ref = PriceReference(channel=Channel.ML, item_id=f"MLB-DEMO-{i}", title=prod.name, product_id=prod.id,
                             status=status, applicable=True, current_cents=current, listed_cents=current,
                             suggested_cents=sug, lowest_cents=sug, selling_fee_cents=fee, shipping_fee_cents=ship,
                             compared=5, verdict=verdict, note=note, profit_at_suggested_cents=profit,
                             checked_at=now, is_demo=True)
        db.add(ref)
        db.flush()
        if proposed:
            db.add(Action(agent_slug="precos", type=ActionType.UPDATE_PRICE, channel=Channel.ML, target_type="anuncio",
                          target_id=str(ref.id), payload={"price_cents": proposed, "old_cents": current,
                                                          "item_id": ref.item_id},
                          original_payload={"price_cents": proposed}, confidence="alta", topic=verdict,
                          reason=note, dry_run=True))

    # --- Avaliações: queixas que se repetem num produto + análise da IA ---------
    caneca = products[0]
    for i, (rate, title, text) in enumerate([
            (2, "Tampa vaza", "A tampa não veda direito, vazou café na bolsa."),
            (1, "Vazou", "Vaza pela tampa quando deita a caneca."),
            (3, "Esperava mais", "Mantém quente, mas a tampa deixa escapar um pouco."),
    ]):
        db.add(ProductReview(channel=Channel.ML, review_id=f"demo-r-{i}", item_id="MLB-DEMO-0", product_id=caneca.id,
                             rate=rate, title=title, content=text, created_at=now - timedelta(days=3 + i * 5),
                             is_demo=True))
    db.add(ProductInsight(product_id=caneca.id, summary="A tampa vaza: é a queixa que mais se repete.",
                          problems=[{"problema": "Tampa não veda", "evidencia": "3 avaliações: \"vaza pela tampa\""}],
                          suggestions=["Testar a vedação de algumas unidades do lote atual",
                                       "Avisar o fornecedor e pedir troca do lote com defeito",
                                       "Explicar no anúncio como fechar a tampa corretamente"],
                          inputs_hash="demo", generated_at=now, is_demo=True))

    # --- Anúncios: nota de qualidade do ML e uma sugestão do agente -----------
    photos = {"bucket": "Fotos", "label": "Adicionar fotos", "title": "Use pelo menos 5 fotos.", "link": None}
    gtin = {"bucket": "Ficha técnica", "label": "Completar código universal", "title": "", "link": None}
    for i, (prod, score, wording, pending, sold) in enumerate([
            (products[3], 38, "Básica", [photos, gtin], 41), (products[4], 55, "Básica", [gtin], 0),
            (products[5], 68, "Satisfatória", [photos], 12), (products[6], 92, "Profissional", [], 230)]):
        quality = ListingQuality(channel=Channel.ML, item_id=f"MLB-Q-{i}", title=prod.name, product_id=prod.id,
                                 score=score, level_wording=wording, pending=pending, sold_quantity=sold,
                                 checked_at=now, is_demo=True)
        db.add(quality)
        db.flush()
        if i == 0:
            new_text = (f"{prod.name} para o dia a dia, prática e fácil de limpar.\n\nCARACTERÍSTICAS\n"
                        "- Material resistente\n- Uso doméstico\n\nGARANTIA E ENVIO\n"
                        "- Garantia de 90 dias contra defeitos de fabricação\n- Envio em até 1 dia útil")
            db.add(Action(agent_slug="anuncios", type=ActionType.UPDATE_LISTING, channel=Channel.ML,
                          target_type="anuncio_texto", target_id=str(quality.id),
                          payload={"item_id": quality.item_id, "description": new_text, "title": None,
                                   "old_title": prod.name, "old_description": f"{prod.name}. Ótimo produto.",
                                   "changes": ["Organizei a descrição em seções", "Incluí garantia e prazo de envio da loja",
                                               "Faltam fotos e o código universal: corrija pelo link no Mercado Livre"]},
                          original_payload={"description": new_text}, confidence="media", topic="anuncio",
                          reason="Descrição reorganizada.", dry_run=True))

    # --- Pós-venda: conversas e uma reclamação --------------------------------
    demo_conversations = [
        # (pacote, status, mensagens [(é da loja?, texto, minutos atrás)], sugestão, precisa de pessoa?, motivo)
        ("demo-p-1", ConversationStatus.PROPOSED,
         [(True, "Olá! Obrigado pela compra. Seu pedido já está sendo preparado.", 600),
          (False, "Oi, quando meu pedido vai ser enviado?", 40)],
         "Olá! Seu pedido está em preparação e será despachado até amanhã. Assim que sair, o rastreio "
         "aparece na sua compra. Obrigado!", False, "O prazo de despacho está nos dados do envio."),
        ("demo-p-2", ConversationStatus.HUMAN,
         [(False, "Um dos itens chegou quebrado, quero trocar.", 25)],
         "", True, "Fala de problema, troca, devolução ou cancelamento: precisa de uma pessoa."),
        ("demo-p-3", ConversationStatus.NEW,
         [(False, "Vocês enviam a nota fiscal junto com o produto?", 8)], None, False, None),
    ]
    # Liga as conversas a pedidos fictícios do Mercado Livre (para mostrar produto e envio).
    demo_ml_orders = list(db.scalars(select(Order.external_id).where(
        Order.is_demo.is_(True), Order.channel == Channel.ML).order_by(Order.ordered_at.desc()).limit(4)))
    for i, (pack, status, messages, suggestion, human, reason) in enumerate(demo_conversations):
        pack = demo_ml_orders[i] if i < len(demo_ml_orders) else pack
        conversation = Conversation(channel=Channel.ML, pack_ref=pack, status=status, remote_status="active",
                                    last_from_buyer=not messages[-1][0], checked_at=now, is_demo=True,
                                    last_message_at=now - timedelta(minutes=messages[-1][2]))
        for j, (from_seller, text, minutes) in enumerate(messages):
            conversation.messages.append(ConversationMessage(
                external_id=f"demo-m-{i}-{j}", from_seller=from_seller, text=text,
                sent_at=now - timedelta(minutes=minutes)))
        db.add(conversation)
        db.flush()
        if suggestion is not None:
            db.add(Action(agent_slug="posvenda", type=ActionType.SEND_MESSAGE, channel=Channel.ML,
                          target_type="conversa", target_id=str(conversation.id), payload={"text": suggestion},
                          original_payload={"text": suggestion}, confidence="baixa" if human else "alta",
                          topic="troca_devolucao" if human else "prazo_entrega", reason=reason,
                          needs_human=human, dry_run=True))
    db.add(Claim(channel=Channel.ML, external_id="demo-c-1",
                 order_ref=demo_ml_orders[3] if len(demo_ml_orders) > 3 else "demo-p-4", status="opened",
                 type="mediations", stage="claim", reason_id="PDD9549", title="Responda o comprador",
                 problem="O produto chegou amassado", description="Ofereça uma solução antes do prazo.",
                 action_responsible="seller", due_date=now + timedelta(hours=20), affects_reputation="affected",
                 seller_actions=[{"action": "send_message_to_complainant", "mandatory": True, "due_date": None}],
                 opened_at=now - timedelta(hours=28), checked_at=now, is_demo=True))

    # --- Devoluções fictícias (Atendimento → Devoluções) ------------------------
    demo_shopee = list(db.scalars(select(Order).where(Order.is_demo.is_(True), Order.channel == Channel.SHOPEE)
                                  .order_by(Order.ordered_at.desc()).limit(4)))
    shopee_returns = [("WRONG_SIZE", "Não serviu na minha moto", "requested", 2),
                      ("WRONG_ITEM", "Veio outro modelo", "accepted", 6),
                      ("PHYSICAL_DMG", "Chegou com a caixa amassada e riscado", "closed", 12),
                      ("CHANGE_MIND", "", "cancelled", 20)]
    for i, (order, (reason, text, status, days)) in enumerate(zip(demo_shopee, shopee_returns)):
        item = order.items[0] if order.items else None
        db.add(Claim(channel=Channel.SHOPEE, external_id=f"demo-r-{i}", order_ref=order.external_id, status=status,
                     type="return", reason_id=reason, title=text or None, refund_cents=order.items_total_cents,
                     items=[{"item_id": "", "model_id": "", "sku": item.sku if item else "", "name": item.title if item else "",
                             "qty": 1}], seller_actions=[], opened_at=now - timedelta(days=days),
                     checked_at=now, is_demo=True))
    for i, (reason, days) in enumerate([("PDD9939", 4), ("PNR9501", 9)]):
        if i < len(demo_ml_orders) - 1:
            db.add(Claim(channel=Channel.ML, external_id=f"demo-c-h{i}", order_ref=demo_ml_orders[i], status="closed",
                         type="mediations", stage="claim", reason_id=reason, seller_actions=[],
                         opened_at=now - timedelta(days=days), checked_at=now, is_demo=True))

    # --- Alertas do dia -----------------------------------------------------
    db.add_all([
        Alert(source="nfe", severity=AlertSeverity.CRITICAL, is_demo=True,
              title="1 pedido pronto para envio está sem nota fiscal",
              detail="Emita a nota no Olist para o pedido não atrasar."),
        Alert(source="posvenda", severity=AlertSeverity.CRITICAL, is_demo=True,
              title="Reclamação aberta no Mercado Livre — responder até amanhã",
              detail="Cliente diz que o produto chegou amassado."),
        Alert(source="estoque", severity=AlertSeverity.WARNING, is_demo=True,
              title="Caneca Térmica Inox 500ml acaba em cerca de 2 dias",
              detail="Restam 4 unidades. Média de 2 vendas por dia."),
        Alert(source="estoque", severity=AlertSeverity.WARNING, is_demo=True,
              title="Kit 6 Sacos a Vácuo: estoque do Olist (2) diferente da Shopee (5)"),
        Alert(source="margem", severity=AlertSeverity.WARNING, is_demo=True,
              title="Kit 10 Potes Plásticos está sendo vendido com prejuízo na Shopee"),
    ])

    db.flush()

    # --- Execuções dos agentes (métrica do dia) -------------------------------
    answered = statuses_today.count(QuestionStatus.ANSWERED)
    waiting = len(statuses_today) - answered
    summaries = {
        "perguntas": f"{answered} respondidas · {waiting} aguardando você",
        "anuncios": "3 sugestões de melhoria nesta semana",
        "estoque": "2 produtos com estoque baixo",
        "precos": "4 sugestões de preço aguardando",
        "posvenda": "1 respondida(s) hoje · 3 aguardando você · 1 reclamação(ões) aberta(s)",
        "avaliacoes": "2 problemas recorrentes encontrados",
        "margem": f"{today_count} vendas calculadas · 1 produto no prejuízo",
        "relatorio": "Próximo envio hoje às 19h",
        "nfe": "1 pedido sem nota",
    }
    for agent in db.scalars(select(Agent)):
        agent.enabled = True
        db.add(AgentRun(agent_id=agent.id, started_at=now - timedelta(minutes=rng.randint(2, 50)),
                        finished_at=now, status="ok", items_processed=rng.randint(3, 40),
                        summary=summaries.get(agent.slug), is_demo=True))

    # --- Promoções do Mercado Livre (fictícias): convites e uma participando ----
    promos = [("P-DEMO-1", "DEAL", "pending", "Semana do Motociclista", 5, "candidate"),
              ("P-DEMO-2", "MARKETPLACE_CAMPAIGN", "started", "Ofertas de Dezembro", 20, "started")]
    discounts = [0.05, 0.10, 0.25, 0.35, 0.15, 0.08]
    for n, (pid, ptype, status, name, days, item_status) in enumerate(promos):
        db.add(Promotion(channel=Channel.ML, external_id=pid, type=ptype, status=status, name=name,
                         start_date=now - timedelta(days=2), finish_date=now + timedelta(days=days + 7),
                         deadline_date=now + timedelta(days=days), checked_at=now, is_demo=True,
                         benefits={"meli_percent": 5, "seller_percent": 10} if ptype == "MARKETPLACE_CAMPAIGN" else None))
        for i, prod in enumerate(products[n * 6:n * 6 + 6]):
            price = prod.price_cents or 0
            promo = round(price * (1 - discounts[i]))
            db.add(PromotionItem(promotion_id=pid, item_id=f"DEMO-{prod.sku}", status=item_status,
                                 price_cents=promo if item_status == "started" else None,
                                 suggested_cents=promo if item_status == "candidate" else None,
                                 original_price_cents=price, meli_pct=5.0 if ptype == "MARKETPLACE_CAMPAIGN" else None,
                                 seller_pct=10.0 if ptype == "MARKETPLACE_CAMPAIGN" else None,
                                 checked_at=now, is_demo=True))

    # --- Concorrentes de olho (fictícios) ------------------------------------
    for n, (prod, delta, ship) in enumerate(zip(products[:3], (-0.08, 0.06, -0.15), (True, False, True))):
        price = round((prod.price_cents or 0) * (1 + delta))
        db.add(CompetitorWatch(item_id=f"MLB99900000{n}", product_id=prod.id, title=f"{prod.name} (outra loja)",
                               price_cents=price, previous_price_cents=round(price * 1.05) if n == 0 else None,
                               price_changed_at=now - timedelta(hours=5) if n == 0 else None,
                               free_shipping=ship, full=n == 2, status="active", available=20,
                               checked_at=now, is_demo=True))

    # --- Catálogo do ML e estoque no Full (fictícios) -------------------------
    for n, (prod, status, delta) in enumerate(zip(products[:4], ("winning", "competing", "sharing_first_place",
                                                                "competing"), (0, -0.06, 0, -0.03))):
        price = prod.price_cents or 0
        to_win = round(price * (1 + delta)) if status == "competing" else None
        db.add(CatalogCompetition(
            item_id=f"MLB77700000{n}", title=prod.name, status=status, price_cents=price, price_to_win_cents=to_win,
            previous_status="winning" if n == 1 else None, status_changed_at=now - timedelta(hours=6) if n == 1 else None,
            winner_price_cents=price if status != "competing" else round(price * (1 + delta)), visit_share=
            {"winning": "maximum", "competing": "minimum", "sharing_first_place": "medium"}[status],
            reasons=["winner_has_better_reputation"] if n == 3 else [],
            boosts=[{"id": "free_shipping", "status": "boosted"},
                    {"id": "fulfillment", "status": "opportunity" if n % 2 else "boosted"}],
            checked_at=now, is_demo=True))
    for n, (prod, avail, blocked) in enumerate(zip(products[:4], (0, 6, 40, 15), (0, 2, 0, 5))):
        detail = [{"status": "damaged", "quantity": blocked, "conditions": [{"condition": "arrived_damaged",
                                                                             "quantity": blocked}]}] if blocked else []
        db.add(FullStock(inventory_id=f"DEMO{n:05d}", item_id=f"MLB88800000{n}", title=prod.name, total=avail + blocked,
                         available=avail, not_available=blocked, detail=detail, checked_at=now, is_demo=True))

    # --- Uso de IA (fictício) ------------------------------------------------
    for _ in range(18):
        db.add(AiUsage(at=day_start + timedelta(seconds=elapsed * rng.random()), agent_slug="perguntas",
                       task="responder_pergunta", model="claude-haiku-5-5",
                       input_tokens=rng.randint(600, 1400), output_tokens=rng.randint(60, 180),
                       cost_brl_millicents=rng.randint(3000, 9000), is_demo=True))

    audit.record(db, actor="system", event="simulacao.carregada", details={"pedidos": order_counter})
    db.commit()
    return {"produtos": len(products), "pedidos": order_counter, "perguntas": len(statuses_today)}


def refresh_demo_if_stale(db: Session) -> bool:
    """No modo simulação, recria os dados se ainda não houver pedidos de hoje.

    Assim a Visão geral sempre mostra um "hoje" realista na demonstração.
    Retorna True se recriou.
    """
    if not get_settings().dry_run:
        return False
    start, end = local_day_bounds_utc(local_today())
    has_today = db.scalar(
        select(func.count()).select_from(Order).where(
            Order.is_demo.is_(True), Order.ordered_at >= start, Order.ordered_at < end
        )
    )
    if has_today:
        return False
    try:
        seed_demo(db)
    except SeedRefused:
        db.rollback()
        return False
    return True
