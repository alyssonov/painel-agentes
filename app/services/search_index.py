"""O que a busca do topo encontra além de produtos, anúncios e pedidos (17/12/2026).

Pedido do dono: "pesquisar absolutamente tudo". Aqui ficam:
- `PAGES`: TODAS as páginas e abas do painel (não só o menu), com palavras que as pessoas
  costumam usar para procurá-las. Página ou aba nova: acrescente aqui.
- `find_records`: perguntas, reclamações, despesas, fornecedores, compras, tarefas, equipe e agentes.
Só leitura; a rota confere a permissão de cada endereço antes de mostrar.
"""

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.services.search import matches

# (endereço, nome, onde fica, ícone, palavras extras)
PAGES: list[tuple[str, str, str, str, str]] = [
    ("/", "Visão geral", "", "home", "inicio dashboard resumo hoje meta ponto de equilibrio mais vendidos"),
    ("/pedidos", "Pedidos", "Operação", "cart", "vendas envios atrasados"),
    ("/pedidos/separacao", "Lista de separação", "Operação › Pedidos", "cart", "separar picking embalar"),
    ("/envios/etiquetas", "Etiquetas de envio", "Operação › Pedidos", "truck", "imprimir etiqueta"),
    ("/envios/conferir", "Conferir embalagem", "Operação › Pedidos", "box", "conferencia bipar codigo"),
    ("/tv", "Modo TV", "Operação › Pedidos", "truck", "envios de hoje tela"),
    ("/produtos", "Produtos", "Operação", "box", "cadastro sku compatibilidade marca"),
    ("/produtos/custos", "Produtos sem custo", "Operação › Produtos", "box", "custo onix informar custo"),
    ("/produtos/juntos", "Produtos que vendem juntos", "Operação › Produtos", "box", "kit combo"),
    ("/anuncios", "Anúncios", "Operação", "tag", "qualidade nota"),
    ("/anuncios/conversao", "Conversão", "Operação › Anúncios", "tag", "visitas vendas"),
    ("/anuncios/tendencias", "Tendências", "Operação › Anúncios", "tag", "mais buscados"),
    ("/anuncios/disputa", "Anúncios que disputam entre si", "Operação › Anúncios", "tag", "disputa"),
    ("/anuncios/sem-ligacao", "Anúncios sem ligação", "Operação › Anúncios", "tag", "sem sku vinculo"),
    ("/anuncios/impulsionar", "Impulsionar na Shopee", "Operação › Anúncios", "tag", "boost"),
    ("/anuncios/massa", "Ações em massa nos anúncios", "Operação › Anúncios", "tag", "massa varios"),
    ("/estoque-precos", "Estoque", "Operação", "layers", "estoque minimo divergencia"),
    ("/estoque-precos/full", "Estoque no Full (Mercado Livre)", "Operação › Estoque", "layers", "full fulfillment"),
    ("/estoque-precos/full-shopee", "Estoque no Full (Shopee)", "Operação › Estoque", "layers", "full fulfillment"),
    ("/compras", "Compras", "Operação", "clipboard", "pedido de compra sugestao de compra repor"),
    ("/compras/novo", "Novo pedido de compra", "Operação › Compras", "clipboard", "comprar"),
    ("/compras/fornecedores", "Fornecedores", "Operação › Compras", "clipboard", "fornecedor"),
    ("/tarefas", "Tarefas", "Operação", "check", "avisos pede atencao afazeres"),
    ("/precificacao", "Correção de preço", "Operação › Precificação", "calc", "precificacao preco margem"),
    ("/precificacao/sugestoes", "Sugestões de preço", "Operação › Precificação", "calc", "preco"),
    ("/precificacao/diferenca", "Preço entre lojas", "Operação › Precificação", "calc", "diferenca ml shopee"),
    ("/precificacao/massa", "Preços em massa", "Operação › Precificação", "calc", "desconto varios precos"),
    ("/precificacao/ml-planilha", "Planilha do ML", "Operação › Precificação", "calc", "excel mercado livre"),
    ("/precificacao/shopee-planilhas", "Planilhas da Shopee", "Operação › Precificação", "calc",
     "excel descontos conferir margens"),
    ("/precificacao/calculadora", "Calculadora", "Operação › Precificação", "calc",
     "saia do prejuizo simular preco lucro margem"),
    ("/precificacao/concorrentes", "Concorrentes", "Operação › Precificação", "calc", "concorrencia"),
    ("/precificacao/catalogo", "Catálogo do ML", "Operação › Precificação", "calc", "catalogo concorrencia"),
    ("/precificacao/promocoes", "Promoções do ML", "Operação › Precificação", "calc", "promocao desconto"),
    ("/precificacao/impostos", "Impostos e custos", "Operação › Precificação", "calc", "imposto aliquota simples"),
    ("/precificacao/taxas", "Tabela de taxas", "Operação › Precificação", "calc", "tarifa comissao"),
    ("/perguntas", "Perguntas", "Atendimento", "chat", "responder clientes"),
    ("/pos-venda", "Pós-venda", "Atendimento", "truck", "mensagens reclamacoes"),
    ("/pos-venda/avaliacoes", "Avaliações e devoluções por produto", "Atendimento › Pós-venda", "truck",
     "avaliacao opiniao"),
    ("/devolucoes", "Devoluções", "Atendimento", "return", "devolucao reclamacao troca"),
    ("/reputacao", "Reputação", "Atendimento", "star", "termometro medalha"),
    ("/margem", "Lucro real", "Financeiro", "coins", "lucro margem vendas"),
    ("/margem/recebimentos", "Recebimentos", "Financeiro", "wallet", "dinheiro a receber liberacao"),
    ("/margem/marketplaces", "Mercado Livre × Shopee por produto", "Financeiro › Lucro real", "coins",
     "comparar marketplaces"),
    ("/margem/frete", "Frete que come a margem", "Financeiro › Lucro real", "coins", "frete"),
    ("/margem/estados", "Vendas por estado", "Financeiro › Lucro real", "map", "mapa estados"),
    ("/financeiro/dre", "DRE do mês", "Financeiro", "file", "resultado demonstrativo"),
    ("/financeiro/caixa", "Caixa previsto", "Financeiro", "wallet", "fluxo de caixa"),
    ("/financeiro/despesas", "Despesas", "Financeiro", "receipt", "aluguel salario contador gastos"),
    ("/publicidade", "Publicidade", "Financeiro", "trend", "ads anuncios pagos mercado ads shopee ads"),
    ("/margem/graficos", "Gráficos", "Financeiro", "chart", "grafico"),
    ("/margem/curva-abc", "Curva ABC", "Financeiro", "star", "abc"),
    ("/assistente", "Assistente", "Inteligência", "chat", "ia perguntar robo"),
    ("/agentes", "Agentes", "Inteligência", "bot", "robos automatico"),
    ("/automacoes", "Automações", "Inteligência", "mail", "email whatsapp relatorio diario"),
    ("/relatorios", "Relatórios", "Inteligência", "file", "relatorio"),
    ("/relatorios/ano", "Relatório do ano", "Inteligência › Relatórios", "file", "anual ano inteiro"),
    ("/relatorios/baixar", "Baixar relatórios", "Inteligência › Relatórios", "file", "planilha baixar"),
    ("/calendario", "Datas fortes", "Inteligência", "calendar", "calendario black friday natal datas"),
    ("/equipe", "Equipe", "Administração", "users", "usuarios senha permissoes pessoas"),
    ("/equipe/produtividade", "Produtividade da equipe", "Administração › Equipe", "users", "produtividade"),
    ("/historico", "Histórico", "Administração", "receipt", "auditoria registro"),
    ("/integracoes", "Contas conectadas", "Administração", "plug", "conectar olist mercado livre shopee integracao"),
]


@dataclass
class Record:
    group: str
    label: str
    sub: str
    href: str


def find_pages(wanted: list[str]) -> list[tuple[str, str, str, str]]:
    """Páginas e abas cujo nome, lugar ou palavras extras têm tudo o que foi digitado."""
    return [(href, label, where, icon) for href, label, where, icon, extra in PAGES
            if matches(wanted, label, where, extra)]


def find_records(db: Session, wanted: list[str], can_open, limit: int, company_id: int) -> list[Record]:
    """Outros cadastros do painel com as palavras buscadas (até `limit` de cada tipo)."""
    from app.models.agent import Agent
    from app.models.expense import Expense
    from app.models.postsale import Claim
    from app.models.purchase import PurchaseOrder, Supplier
    from app.models.question import Question
    from app.models.task import Task
    from app.models.user import User

    out: list[Record] = []

    def take(group, rows, texts, label, sub, href):
        count = 0
        for row in rows:
            if matches(wanted, *texts(row)):
                out.append(Record(group, label(row), sub(row), href(row)))
                count += 1
                if count >= limit:
                    break

    if can_open("/perguntas"):
        take("Perguntas", db.scalars(select(Question).order_by(Question.asked_at.desc()).limit(3000)),
             lambda q: (q.text, q.listing_title, q.answer_text), lambda q: q.text or "",
             lambda q: q.listing_title or "", lambda q: "/perguntas")
    if can_open("/pos-venda"):
        take("Reclamações", db.scalars(select(Claim).order_by(Claim.id.desc()).limit(3000)),
             lambda c: (c.title, c.problem, c.description, c.order_ref, c.external_id),
             lambda c: c.title or c.problem or f"Reclamação {c.external_id}",
             lambda c: f"pedido {c.order_ref}" if c.order_ref else "", lambda c: "/pos-venda")
    if can_open("/financeiro/despesas"):
        take("Despesas", db.scalars(select(Expense).order_by(Expense.name)),
             lambda e: (e.name, e.category, e.notes), lambda e: e.name, lambda e: e.category or "",
             lambda e: "/financeiro/despesas")
    if can_open("/compras"):
        take("Fornecedores", db.scalars(select(Supplier).order_by(Supplier.name)),
             lambda s: (s.name, s.contact, s.notes), lambda s: s.name, lambda s: s.contact or "",
             lambda s: "/compras/fornecedores")
        take("Compras", db.scalars(select(PurchaseOrder).order_by(PurchaseOrder.id.desc()).limit(2000)),
             lambda p: (p.number, p.notes, p.supplier.name if p.supplier else None),
             lambda p: f"Pedido de compra {p.number or p.id}",
             lambda p: p.supplier.name if p.supplier else "", lambda p: f"/compras/{p.id}")
    if can_open("/tarefas"):
        take("Tarefas", db.scalars(select(Task).where(Task.is_active.is_(True)).order_by(Task.title)),
             lambda t: (t.title,), lambda t: t.title, lambda t: "", lambda t: "/tarefas")
    if can_open("/equipe"):
        take("Equipe", db.scalars(select(User).where(User.company_id == company_id, User.is_active.is_(True)).order_by(User.name)),
             lambda u: (u.name, u.username), lambda u: u.name, lambda u: "", lambda u: "/equipe")
    if can_open("/agentes"):
        take("Agentes", db.scalars(select(Agent).order_by(Agent.position)),
             lambda a: (a.name, a.description), lambda a: a.name, lambda a: a.description or "",
             lambda a: "/agentes")
    return out
