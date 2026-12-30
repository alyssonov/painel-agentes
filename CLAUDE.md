# CLAUDE.md — Painel de Agentes (Mercado Livre + Shopee + Olist ERP)

Este arquivo orienta qualquer sessão do Claude Code neste repositório.
Leia-o inteiro antes de mudar qualquer coisa. A arquitetura detalhada está em
`docs/ARQUITETURA.md`. A visão do produto (para onde ele vai) está em
`docs/VISAO_PRODUTO.md`; o diagnóstico e o plano atuais em
`docs/DIAGNOSTICO_E_PLANO.md`; o plano (ainda não aprovado) de trocar o Olist em
`docs/PLANO_SUBSTITUIR_OLIST.md`. Tudo que depende do usuário fica em
`PENDENCIAS.md` (mantenha atualizado a cada entrega).

## O que é o projeto

Nome do produto: **Gerente do Ano** (logo em `app/web/static/img/`, nas cores do tema escuro — azul-noite com destaque `#3B82F6`; "GERENTE" em Inter e "do ano" em Orbitron, ambas OFL, convertidas em contornos: selo
circular completo com o robô no login; só o robô, em círculo, na aba do navegador e no atalho do celular;
no menu lateral só o nome "Gerente do ano", maior, sem o robô — pedido do dono em 30/12/2026).

Sistema único com painel web onde agentes de IA automatizam o dia a dia de uma
loja que vende no **Mercado Livre** e na **Shopee**, usando o **Olist ERP
(antigo Tiny)** como sistema de gestão. O painel será apresentado ao dono da
loja: precisa ser **confiável, seguro e fácil para quem não é técnico**.

## Regras inegociáveis

1. **Só APIs oficiais.**
   - Olist ERP: API REST v3 com OAuth 2.0.
   - Mercado Livre: API oficial (developers.mercadolivre.com.br).
   - Shopee: Shopee Open Platform (API v2 oficial).
   - WhatsApp: WhatsApp Business Platform (Cloud API oficial da Meta).
   - **Proibido:** automação de navegador (Selenium, Playwright etc.), scraping,
     bibliotecas não oficiais, endpoints não documentados.
   - Antes de implementar qualquer integração, **consulte a documentação oficial
     atual** e registre no código (comentário) o link e a data da consulta.
2. **O Olist é a fonte da verdade.**
   - O cliente do Olist é **somente leitura**. Ele não deve ter nenhum método que
     escreva no Olist.
   - O sistema **nunca altera estoque** (nem no Olist nem nos anúncios: o Olist
     sincroniza o estoque com os marketplaces; o painel só avisa divergências) e
     **nunca emite, cancela ou altera notas fiscais**. Isso continua no Olist.
   - O Gerente do Ano pode ter **cadastro complementar** próprio (compatibilidade
     com motos, fornecedor, custo do Onix, estoque mínimo…), guardado só no seu
     banco — decisão do dono em 26/11/2026.
3. **Humano no controle.**
   - Toda ação que fala com cliente (resposta, mensagem) ou muda preço/anúncio
     vira uma **Ação proposta** que espera aprovação manual.
   - Cada agente tem uma chave "manual / automático" no painel. O padrão é
     **manual**. No automático, a ação só é executada se passar pelas regras e
     limites do agente (ex.: margem mínima, confiança alta).
   - Toda escrita externa passa obrigatoriamente pelo **`ActionGateway`**
     (`app/core/actions.py`). Nenhum agente chama método de escrita de
     integração diretamente.
4. **Modo simulação (`DRY_RUN=true`) é o padrão.**
   - **Nunca** faz chamadas de escrita reais (responder cliente, mudar preço,
     anúncio etc.). Só é desligado quando o dono decidir, editando o `.env`.
   - Sem conta conectada, mostra a loja fictícia (`is_demo`). Com conta real
     conectada, **lê dados reais** (leitura é segura: o cliente do Olist não
     tem escrita), e a loja fictícia é apagada.
   - Sem etiqueta no topo: a etiqueta "Modo simulação" foi removida a pedido do dono
     em 03/12/2026. O aviso continua onde importa: toda aprovação no modo simulação
     mostra "Modo simulação: nada foi enviado/alterado" (manter essas mensagens).
   - Mensagens **internas** (relatórios para a própria loja, por e-mail ou
     WhatsApp) não são ações para clientes: são enviadas também no modo
     simulação, pelo `app/notify/`, e ficam registradas em `reports` e no
     `audit_log`. Mensagens para clientes continuam só pelo `ActionGateway`.
5. **Segurança.**
   - Segredos só no `.env` (nunca no código, nunca no git). Manter
     `.env.example` atualizado e comentado.
   - Login com senha no painel (hash Argon2, sessão em cookie seguro, CSRF).
   - Tokens OAuth guardados **criptografados** no banco (Fernet, chave no
     `.env`) e renovados automaticamente antes de expirar.
   - Nunca registrar tokens, senhas ou dados pessoais completos nos logs.
6. **Auditoria.** Tudo que um agente faz gera registro em `audit_log`: o quê,
   quando, qual pedido/anúncio/pergunta, qual agente, se foi aprovado, por quem
   e o resultado. O `audit_log` é só de inserção (nunca update/delete).
7. **Custos de IA sob controle.**
   - Usar a Claude API com o **modelo mais barato que resolve a tarefa**
     (configurável por tarefa em `app/ai/models.py`; padrão: Haiku para
     classificação e respostas curtas, Sonnet só para geração de anúncios e
     análises semanais).
   - Limitar o contexto enviado (histórico curto, só os campos necessários da
     ficha do produto).
   - Cache de respostas repetidas (`ai_cache`) e uso de prompt caching da API.
   - Registrar tokens e custo estimado de cada chamada (`ai_usage`) e respeitar o
     teto diário `AI_DAILY_BUDGET_BRL`. O gasto **não aparece** para quem usa o
     painel (nem no e-mail do relatório) — decisão do dono em 27/11/2026.
8. **Limites das APIs.** Cada integração tem limitador de taxa próprio,
   tentativas automáticas com espera exponencial (só para erros temporários) e
   alerta no painel quando a integração cai.
9. **Código.** Simples, organizado por módulos, **comentários e docstrings em
   português**, nomes de variáveis/funções em inglês. Cada módulo novo vem com
   testes. README explica instalação, configuração e uso.

## Fluxo de trabalho

- O projeto é construído **uma fase por vez** (ver `docs/ARQUITETURA.md`, seção
  "Fases"). Ao fim de cada fase: parar, explicar como testar e esperar a
  confirmação do usuário antes de seguir.
- Não adiantar funcionalidades de fases futuras.
- Toda mudança no banco vem com migração Alembic.
- Testes nunca fazem chamadas de rede reais (usar clientes falsos ou `respx`).
- O servidor usa PostgreSQL (`docker-compose.yml`, guia em `docs/IMPLANTACAO.md`):
  mudança no banco deve passar também com `TEST_POSTGRES_URL=postgresql+psycopg://...`
  (os testes recriam as tabelas desse banco — use um banco só de teste).

## Stack

- Python 3.12, FastAPI, SQLAlchemy 2 + Alembic, Pydantic Settings.
- Painel: templates Jinja2 + HTMX + CSS próprio (sem build de frontend).
- Agendador: APScheduler em um processo `worker` separado do `web`.
- Banco: PostgreSQL em produção, SQLite em desenvolvimento.
- HTTP: httpx; tentativas: tenacity.
- Testes: pytest, pytest-asyncio, respx.
- Implantação: Docker Compose (web, worker, postgres, caddy com HTTPS).

## Comandos

O usuário trabalha no **Windows** (sem `make`). Os comandos oficiais são os do
`tarefas.py`, que funciona em qualquer sistema; o `Makefile` é só um atalho
equivalente para Mac/Linux. Ao criar um comando novo, adicione nos dois.

```bash
python tarefas.py install    # cria o .venv e instala as dependências
python tarefas.py setup      # cria o .env com chaves novas (não sobrescreve)
python tarefas.py migrate    # aplica as migrações do banco
python tarefas.py user       # cria um usuário do painel (ou redefine a senha)
python tarefas.py seed-demo  # recria os dados de simulação (só com DRY_RUN=true)
python tarefas.py dev        # sobe o painel em http://localhost:8000
python tarefas.py worker     # sobe o agendador dos agentes
python tarefas.py test       # roda os testes
python tarefas.py diagnostico  # situação dos envios do Mercado Livre (sem dados de clientes)
python tarefas.py diagnostico-recebimentos  # de onde prever os recebimentos (sem dados de clientes)
python tarefas.py diagnostico-precos  # referências de preço do ML para os anúncios (só leitura)
python tarefas.py diagnostico-devolucoes  # como o ML entrega reclamações/devoluções (sem dados de clientes)
python tarefas.py backup     # cópia de segurança do banco (data/backups/)
python tarefas.py atualizar  # git pull + dependências novas + cópia do banco + migrações
python tarefas.py iniciar    # atualizar + liga o painel + abre o navegador; depois se atualiza sozinho (git a cada minuto)
```

O usuário liga o painel com dois cliques em `Iniciar painel.bat`, que só chama
`tarefas.py iniciar`. **Não altere o .bat** (o Windows lê .bat enquanto
executa, e o `git pull` poderia trocá-lo no meio): coloque a lógica no
`tarefas.py`. No Mac, o equivalente é `Iniciar painel.command` (mesma regra:
só chama `tarefas.py iniciar`; o conteúdo fica entre `{ }` para o bash ler tudo
antes de rodar). Toda fase nova deve funcionar só com esse fluxo (migrações
automáticas, nada manual).

## Convenções de código

- Dinheiro sempre em centavos (inteiro, colunas `*_cents`); formatar com
  `app/core/money.py`.
- Datas no banco em UTC sem fuso (`utcnow()`); "hoje" é calculado no fuso da
  loja com `app/core/timeutil.py`.
- Registros da simulação têm `is_demo=true`.
- **Multiempresa:** tabela nova de dados herda `CompanyScoped`
  (`app/models/company.py`) e unicidades incluem `company_id`. O filtro por
  empresa é automático (`app/core/tenant.py`); nunca contorne com
  `all_companies=True` sem necessidade. Ver `docs/ARQUITETURA.md` §28.
- Integrações ficam em `app/integrations/<nome>/` (auth, client, mapping,
  dates); a leitura API → banco fica em `app/sync/`. Testes de integração usam
  APIs simuladas com `respx` (ex.: `tests/olist_fake.py`).
- **Relatório do ano** (Relatórios → Relatório do ano, `/relatorios/ano`, pedido do dono em 16/12/2026): o Olist
  não tem o ano inteiro, então as vendas vêm direto do ML e da Shopee (só leitura) para `year_sales`, pela
  busca `app/sync/year_history.py` (worker, a cada 10 min, em fatias: ML 1 mês por vez em /orders/search e
  frete em /shipments/{id}/costs; Shopee 15 dias por vez + escrow; andamento em store_settings
  `ano_<ano>_ml|shopee`). Contas em `app/services/year_report.py` (custo da época, kit "2x123/1x456",
  impostos — com alíquota (%) e despesa informáveis mês a mês na página —, outros custos, publicidade e despesas). Publicidade do ML pela **fatura** (`ads_billing`, encargo PADS, 12 períodos,
  1 leitura por dia — as métricas do Mercado Ads só voltam 90 dias); Shopee Ads volta 6 meses (limite da API). Não mistura com `orders` (Olist).
- **Ficha do produto** (Etapa 1 do plano de trocar o Olist, aprovada em 21/12/2026 — `docs/PLANO_SUBSTITUIR_OLIST.md`):
  `product_records` (`app/services/product_records.py`): nome, unidade, NCM, EAN, origem, categoria, peso (g),
  medidas (mm), kit e descrição. Nasce da leitura do detalhe do Olist (`sync_brands` → `apply_olist`) e depois é
  editada na página do produto; as leituras seguintes só atualizam `olist_data`, e o que difere aparece como
  "No Olist: …" (filtros "Ficha diferente do Olist" e "Ficha incompleta" em Produtos). O Olist continua sem
  nenhuma escrita; o resto do painel ainda usa os dados de `products`.
- **Custo na época da venda:** a sincronização do Olist guarda cada mudança de custo em
  `product_cost_changes`; comparações entre meses (ex.: "Margem caiu", `app/services/product_compare.py`)
  usam o custo da época. O Lucro real do dia a dia continua com o custo de hoje.
- Olist: token de acesso vale 4 h e refresh token **1 dia** — a sincronização
  periódica renova; passou disso, a pessoa precisa clicar em "Conectar de novo".
- Clientes de API herdam de `ReadOnlyApiClient` (`app/integrations/http.py`),
  que só faz GET. Métodos públicos só `get_*`/`iter_*`. Escrita em marketplace
  fica em módulo separado, importado só pelo `ActionGateway`.
- **Etiquetas de envio** (`app/services/labels.py`): imprimir não muda pedido,
  preço, estoque nem fala com cliente, então não passa pelo `ActionGateway` e
  funciona no modo simulação (fica no `audit_log`). A Shopee exige POST até para
  gerar a etiqueta: isso fica só em `app/integrations/shopee/labels.py`. Organizar
  o envio (ship_order) continua fora do painel.
- Mercado Livre e Shopee exigem redirect HTTPS público: usamos a página de
  repasse do repositório `alyssonov/painel-retorno` (GitHub Pages).
- Toda rota POST usa a dependência `verify_csrf`; toda página usa
  `current_user`, que também confere a permissão pela tabela `ROUTE_RULES` de
  `app/core/permissions.py` — rota nova: acrescente a regra lá (sem regra, exige
  "ver o painel"). Nos templates, `can("ver_financeiro")` esconde o que a pessoa
  não pode ver (esconder não substitui a conferência no servidor).
- **Assistente de IA** (`app/ai/assistant.py`, `app/ai/assistant_tools.py`): as
  consultas dele são SÓ LEITURA e respeitam as permissões de quem pergunta;
  dado novo para o assistente = nova consulta lá (com teste). Nunca dar a ele
  ferramenta que escreva ou fale com cliente.
  Visual (prévia 3, 04/12/2026): cabeçalho com o robô e botões em ícone; sugestões em
  lista com ícone e seta logo acima da caixa de pergunta arredondada (enviar = seta dentro dela).
- **Topo de todas as páginas** (30/12/2026, pedido do dono): Buscar, cores, data de hoje "QUA 30 DEZ" (`today_parts` em `app/core/timeutil.py`, no lugar do antigo "Minha loja"; é botão que abre Recebimentos para quem pode ver o financeiro) e Sair.
- **Busca geral** (17/12/2026, pedido do dono): caixa no topo, abre `/busca`
  (`app/web/routes/search.py`): TODAS as páginas e abas (`PAGES` em `app/services/search_index.py` — página nova entra lá; um teste confere), produtos, anúncios, pedidos de 90 dias, perguntas, reclamações, despesas, fornecedores, compras, tarefas, equipe e agentes, só o que a pessoa pode abrir; sugestões enquanto digita (`/busca/sugestoes`, JSON montado pelo `app.js`).
- **Busca:** toda caixa de busca usa `app/services/search.py` (palavras em
  qualquer ordem, sem acento) — nunca `LIKE '%frase inteira%'`.
- Sem scripts/estilos inline nem de terceiros (CSP `'self'`): JS e CSS ficam
  em `app/web/static/`. Única exceção: fotos direto dos servidores de imagem do ML/Shopee e das
  fotos dos produtos no Olist (`app/core/images.py`, só https; do Olist, só os servidores que
  aparecem nas fotos guardadas). A foto do produto é a do Olist; sem ela, a do anúncio.

## Visual do painel

- Identidade visual (decisão de 26/11/2026, etapa 2): **tema escuro**
  (estrutura da referência "Qo_Shop" + cores da referência "Pi ERP"). **Tema
  único:** o tema claro foi removido em 01/12/2026 (decisão do dono, para
  reforçar a identidade). **Cores por pessoa (17/12/2026, pedido do dono):** além do padrão
  Azul, cada pessoa pode escolher no botão de paleta do topo um destes temas (nomes curtos, Oceano
  removido e Cinza incluído em 18/12/2026, pedido do dono): Roxo, Verde, Cinza, Preto e Branco, e desde 30/12/2026 também **Noite** (preto azulado com o azul `#3B82F6` do botão Entrar — o azul elétrico `#1E6BFF` saiu em 30/12/2026, variação 45 das prévias, pedido do dono; botões marcados, principais e o item marcado do menu nas cores do quadradinho do ícone do título — fundo azul-marinho e texto `#3B82F6`; títulos dos grupos do menu também em `#3B82F6`) — cada um com um
  painelzinho de prévia na escolha (`.mini-<tema>`) (`app/core/themes.py`, `users.theme`, variáveis em
  `html[data-theme="…"]` no app.css e o símbolo em `static/img/robo-<tema>.svg`). As cores de aviso mantêm o
  significado em todos. Não criar outros temas sem pedido do dono. Fundo `--bg #0A101C`, cards
  `--card #111A2B`, destaque azul `--accent #3B82F6`, **formato arredondado e sem bordas** (30/12/2026,
  pedido do dono: cartões 26px, botões/campos/menu/ícones em pílula, sem contornos nem traço no item ativo do
  menu — bloco no fim do app.css, só na tela; no tema Branco os campos mantêm o contorno), **um espaço só entre blocos e cartões** (`--gap`, 18px — sem margem
  própria nos blocos da página; decisão de 04/12/2026), fonte **Inter** nas palavras e nos números (a mais parecida com a SF Pro da Apple, que só pode ser usada em aparelhos Apple; pedido do dono em 15/12/2026 — antes Work Sans + Archivo com o 3 da Sora; arquivos em `app/web/static/fonts/`, licença OFL — não trocar sem pedido do dono). Todas as
  cores são variáveis em `:root` no `app/web/static/css/app.css` — **nunca usar
  cor fixa** fora delas (impressão é a exceção: preto no branco).
- Precificação: calculadora "Saia do Prejuízo" (do dono), em
  `app/web/static/js/calculadora.js` — ver `docs/ARQUITETURA.md` §34.
- **Planilhas da Shopee** (Precificação → Preços, 08/12/2026, `app/services/shopee_sheets.py`): a pessoa
  envia o "Informações de vendas" baixado da Shopee; o painel devolve a planilha de **preços** (abaixo
  da margem: passo desta semana da Correção de preço, ou direto ao ideal com a caixinha "Subir direto ao
  preço ideal" — pedido do dono em 08/12/2026; só as linhas que mudam, estoque intacto) e a de
  **descontos** (acima da margem: preço de desconto = recomendado; desconto máximo opcional; até 1.000
  por arquivo; esgotados ficam de fora — a Shopee recusa). "Conferir margens": envia a de vendas e a da
  promoção e vê a margem de cada produto no preço final (`check_margins`). Nada é enviado à Shopee. Não inventar "preço cheio" para dar desconto (CDC art. 37). Mercado Livre: **Planilha do ML** (Precificação → Preços, 08/12/2026, `app/services/ml_sheet.py`): a pessoa envia a planilha "Alterar pelo Excel" do ML e recebe o mesmo arquivo só com as linhas que mudam, coluna Preço = ideal da Correção (abaixo da margem sobe; acima: fica, desce ao ideal, ou "preço de antes + desconto até o ideal" — o dono quer os 10% NA PROMOÇÃO, 08/12/2026: volta ao preço da planilha e o desconto sai em Preços em massa; sem venda em 30 dias = frete estimado, não desce nem ganha desconto — desde 09/12/2026 a sincronização lê a tarifa e o frete reais de cada anúncio (`sync_listing_costs`: listing_prices + shipping_options/free) e esses deixam de ser estimativa; queda >50%, ideal >2× e variações ficam de fora); preço de hoje = o da planilha. Também "Baixar lista do Mercado Livre" na Correção de preço (`ml_price_list`) — abaixo da margem sobe o preço; acima, desconto até o ideal; para corrigir à mão no ML. Automático (com aprovação): Precificação → Preços em massa, regras "Preço ideal da Correção de preço" (sobe) e "Desconto até o preço ideal" (desconto individual PRICE_DISCOUNT, 14 dias — o máximo do ML; subir o preço apaga o desconto, então sobe primeiro).
- Menu lateral em **grupos** (`NAV_GROUPS` em `app/web/templating.py`): Visão
  geral; Operação (Pedidos, Produtos, Anúncios, Estoque, Compras, Tarefas, Precificação); Atendimento
  (Perguntas, Pós-venda, Reputação); Financeiro (Lucro real, Recebimentos, DRE do mês, Caixa previsto,
  Despesas, Publicidade, Gráficos, Curva ABC); Inteligência (Assistente, Agentes, Automações, Relatórios, Datas fortes); Administração (Equipe, Contas
  conectadas). Grupos sempre abertos (o menu recolhível foi desfeito a pedido do dono
  em 04/12/2026). O menu só mostra o que a pessoa pode abrir. O item ativo é o endereço mais
  específico (`active_nav`). O status das contas fica só na página Contas
  conectadas (sem quadro no pé do menu — decisão do dono em 26/11/2026), uma conta
  por linha (nome à esquerda, situação e botões à direita — sugestão 10, 04/12/2026).
  Título de toda página com o ícone da seção do menu num quadradinho azul (`page_icon`,
  sugestão 11); Tarefas com barra de progresso do dia e horário à direita (sugestão 9).
  Sugestões 12, 13, 14 e 16 (05/12/2026): DRE com degraus "Para onde foi o dinheiro das vendas"
  (`waterfall` em `app/services/dre.py`; posição das barras em `data-left`/`data-width`, aplicada pelo
  `app.js` — CSP sem `style=`); Recebimentos dia a dia em **calendário** (azul mais forte = mais
  dinheiro; no celular vira lista); Equipe com **um cartão por pessoa** (iniciais, papel, "Editar" abre o
  cartão na linha toda, cartão tracejado "Adicionar pessoa"); Agentes com a faixa de situação no topo
  (verde funcionando, âmbar precisa de você, vermelho erro). A saudação com resumo (15) foi recusada.
- **Cores de status, com significado fixo** (variáveis `--ok`, `--warn`,
  `--danger`, `--info` e versões `-soft`): verde = tudo certo; âmbar = atenção
  / precisa de você; vermelho = problema / urgente; azul = informação / em
  andamento. Usar pouco, só para sinalizar; sempre junto com texto ou ícone
  (nunca só a cor); texto colorido com contraste ≥ 4,5:1. Cores ficam como
  variáveis em `:root` no `app/web/static/css/app.css`.
- **Ordem da Visão geral (15/12/2026, pedido do dono):** grade `.ov-grid` — cartões de hoje; Vendas
  (2/3) | "O que pede atenção" (1/3, avisos um embaixo do outro); Mais vendidos | Por marketplace | Meta
  do mês (1/3 cada; o Ponto de equilíbrio fica DENTRO do quadro da Meta, `.goal-combo`; os dois em BARRAS; "Mudar a meta" abre o campo no lugar do valor (`data-goal-edit` no app.js) troca o valor pelo campo sem mexer nada; valor em cima e o nome embaixo ("R$ x,xx" / "Meta do mês", como "Por marketplace / este mês"); "Mudar a meta"/"Ver o DRE" logo depois do valor; o selo do ritmo embaixo da %, acima da barra; "Faltam R$ x" embaixo da barra; valores com centavos; "No ritmo atual, fecha em R$ x" e "No ritmo atual, chega em x dias" — opção 3 do dono, 18/12/2026); Este mês;
  Faturamento na largura toda; por último, "Despachar hoje" (18/12/2026). O quadro "Pedidos/Envios de hoje" saiu da Visão geral (fica no modo TV,
  com atalho na página Pedidos). Onde o texto abaixo disser outra ordem, vale esta.
  "O que pede atenção" tem botão "Ver em Tarefas" (`/tarefas#avisos`): em Tarefas, todos os avisos abertos
  por tipo (`alert_filter.grouped`), com detalhe, desde quando e o botão da página que resolve
  (`overview_extras.alert_action`) — só leitura, o aviso some sozinho quando o problema é resolvido.
- Visão geral: saudação; 4 cards de hoje (faturamento, margem média real,
  pedidos hoje, ticket médio hoje — perguntas e reputação saíram dali em 04/12/2026 —, sem faixa colorida (as faixas finas no topo dos cartões e a barra do lado dos avisos saíram em 15/12/2026, decisão do dono — a situação fica no selo/etiqueta) e
  variação em relação a ontem, números que "sobem" ao abrir); "O que pede atenção hoje" logo abaixo dos cards (antes do gráfico — troca pedida pelo dono em 04/12/2026); gráfico de comparação
  com filtro **Dia / Semana / Mês** (abre em **Semana**; valor no tamanho dos cards de hoje + lista de 4 números com linhas (prévia A, 04/12/2026);
  atual × anterior até o mesmo ponto, dica ao passar o mouse em cada hora/dia,
  `app/services/overview_extras.py`, `?comparar=`); "O que pede atenção hoje" em
  **1 linha** (3 avisos + "Ver mais"; filtro por pessoa num botão com ícone (sem número de escondidos), caixinhas (lista simples, sem chaves estilo celular) com botão Aplicar,
  "Mostrar tudo" e "Ocultar tudo" — 04/12/2026); 4 cards
  "Este mês" (faturamento, lucro real, pedidos, ticket médio, comparados com o mesmo período do
  mês passado — `app/services/month.py`) e, logo abaixo (ordem do dono, 04/12/2026), meta e ponto
  de equilíbrio em **anéis** (verde no ritmo, âmbar atrás do ritmo); gráfico de faturamento (últimos 30/60/90 dias ou um mês, com
  "Comparar com" outro mês — `app/services/revenue_view.py`, `?fat=`, `?fat_mes=`, `?fat_comp=`) + "Por marketplace" (Dia / Semana / Mês, abre no mês — `?canais=`); "Mais vendidos" (nome abre o produto, % do total ao lado da barra, setas de posição contra o período anterior; Dia / Semana / Mês e Valor / Unidades; o gráfico de comparação também tem Valor / Unidades — `?medida=`, `?mais=`, `?por=`); kanban **"Pedidos de hoje"**
  por último (todos os pedidos, com rolagem em cada coluna; Em aberto, Embalado, Enviado,
  Com problema; cartão só com marketplace, produto, valor e unidades, e o motivo em "Com problema"; sem botão de imprimir etiquetas — decisão do dono em 04/12/2026) com filtro Todos / Mercado Livre / Shopee. Sem "Agentes agora",
  sem atalhos no topo e sem "Últimas vendas" (decisão do dono em 04/12/2026). Regra do dono:
  **"Faturamento hoje" = o que foi VENDIDO hoje**; o quadro = o que **precisa
  ser DESPACHADO hoje** (prazo de despacho/SLA do marketplace, tabela
  `shipments`) + atrasados; Full fica de fora. Shopee: prazo até daqui a 24 h (o "Dentro das 24h" do Envio em
  massa é o que sai hoje — 18/12/2026); não pagos ficam de fora; Embalado na Shopee = documento de envio gerado (a nota do Olist não conta). Embalado no ML = etiqueta impressa
  (`ready_for_pickup`/`printed`); `ready_to_print`/`invoice_pending` = Em aberto (a nota do Olist também não conta — 18/12/2026). ML
  Coleta: duas janelas (12h–14h e 15h–17h); o ML só informa o início (SLA, `pickup_promise` vem vazio), então o fim = início + 2 h (`final_deadline`, quadro mostra "coleta 12:00–14:00"), e o SLA é relido no dia do despacho. Atrasado só quando o
  próprio ML não diz "a tempo" (`shipments.sla_status`, `is_late` em `dashboard.py` — 18/12/2026). Atrasado vai para "Com problema" (com
  "ver quais"), pedido do dono em 18/12/2026. A página Pedidos mostra esse quadro em "Despachar hoje". Sem conta real (simulação), o
  quadro mostra os pedidos fictícios do dia.
- **Listas de escolha** (decisão do dono em 04/12/2026, prévia 5): todo `<select>` abre uma
  janelinha escura do painel (`app.js`, classes `.pick-*`); lista de meses ("2026-12") abre um
  calendário de meses. O `<select>` continua no formulário (muda o valor e dispara `change`).
  `data-native` mantém a lista do sistema; no celular fica a do aparelho. O quadro Faturamento
  tem altura fixa (filtros e resumo de 2 linhas em todos os modos).
- Linguagem do painel: português simples, sem jargão técnico.
- **Porcentagens com 1 casa decimal** em todo o painel (ex.: "18,3%", setinhas de variação também — pedido do dono, 18/12/2026): sem a vírgula quando a casa é zero ("18%", não "18,0%" — pedido do dono, 30/12/2026); use `|pct` / `format_pct`; só regras configuradas (ex.: "10% por semana") ficam inteiras.
- **Singular/plural pela quantidade** (decisão do dono em 04/12/2026): nunca escrever
  "pedido(s)", "reclamação(ões)" nem abreviar "un.". Use `plural` de `app/core/text.py`
  (`plural(n, "pedido")` → "1 pedido" / "3 pedidos"; nos templates
  `{{ n|plural('pedido') }}` e `|plural_words` para concordar verbo/adjetivo).
- Leitura (decisão de 03/12/2026, ver `docs/ARQUITETURA.md`, "Layout simplificado"):
  subtítulo de 1 linha + "Como é calculado?" (`details.howto`) no lugar de texto
  longo; estado vazio com uma frase (`.empty-friendly`); título da página igual
  ao nome no menu; Precificação em 4 grupos com subabas. Aprovar/descartar em
  cartões `[data-card]` funciona sem recarregar (aviso no canto); filtros aplicam
  sozinhos.
