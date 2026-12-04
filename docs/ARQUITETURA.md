# Arquitetura — Painel de Agentes (Fase 0)

Documento de proposta. Nada aqui é código ainda; serve para alinharmos antes da
Fase 1.

---

## 1. Decisões de stack (e por quê)

| Camada | Escolha | Por quê |
|---|---|---|
| Backend | **Python 3.12 + FastAPI** | Como sugerido. Bom suporte a async (muitas chamadas de API em paralelo), tipagem com Pydantic, SDK oficial da Anthropic em Python. |
| Painel | **Jinja2 + HTMX** (em vez de Next.js) | Um único projeto, uma única linguagem, sem etapa de build e sem segundo servidor. Para um painel de filas, cards e botões "Aprovar", HTMX entrega a interatividade necessária com muito menos peças para manter. Se no futuro quiserem app mobile, a API JSON já existirá. |
| Agendador | **APScheduler em processo `worker` separado** | Se o painel reiniciar, os agentes continuam; e um agente pesado não deixa o painel lento. Job store no próprio banco, para não perder agendamentos. |
| Banco | **PostgreSQL** (prod) / **SQLite** (dev) via SQLAlchemy 2 + Alembic | Como sugerido. Migrações versionadas. |
| HTTP | **httpx** + **tenacity** | Cliente async com timeouts; tentativas com espera exponencial. |
| Criptografia | **cryptography (Fernet)** | Tokens OAuth criptografados no banco com chave no `.env`. |
| Login | Sessão por cookie (`HttpOnly`, `Secure`, `SameSite=Lax`) + hash **Argon2** + CSRF | Simples e seguro para poucos usuários. Bloqueio após tentativas erradas. |
| IA | **Claude API** (SDK `anthropic`) | Modelo configurável por tarefa; ver seção 7. |
| E-mail | SMTP (qualquer provedor) | Sem dependência de fornecedor. |
| WhatsApp | **WhatsApp Business Platform – Cloud API** (Meta) | Oficial. Exige template aprovado para mensagens iniciadas pela empresa (o relatório diário). |
| PDF | **WeasyPrint** | Gera o PDF a partir do mesmo HTML/CSS do painel. |
| Implantação | **Docker Compose**: `web`, `worker`, `db`, `caddy` | Caddy dá HTTPS automático no VPS. |

---

## 2. Visão geral

```
                    ┌──────────────── Painel (navegador) ────────────────┐
                    │  Login · Visão geral · Filas de aprovação · Agentes │
                    └──────────────────────────┬─────────────────────────┘
                                               │ HTTPS (Caddy)
┌──────────────────────────────────────────────▼──────────────────────────────┐
│ web (FastAPI)                                                               │
│   rotas do painel ── serviços ── ActionGateway (aprovar/rejeitar/executar)  │
└──────────────┬──────────────────────────────────────────────┬───────────────┘
               │                     PostgreSQL               │
┌──────────────▼──────────────────────────────────────────────▼───────────────┐
│ worker (APScheduler)                                                        │
│   Sincronizadores (leem APIs → banco)     Agentes (leem banco → propõem)    │
│        │                                         │                          │
│        ▼                                         ▼                          │
│   Integrações: OlistClient (só leitura) · MercadoLivreClient · ShopeeClient │
│                WhatsAppClient · EmailClient · ClaudeClient                  │
│   (em DRY_RUN, cada uma é trocada pela versão Fake com dados fictícios)     │
└─────────────────────────────────────────────────────────────────────────────┘
```

### Princípios

1. **Sincronizar ≠ agir.** Os *sincronizadores* só leem as APIs e gravam um
   espelho no banco (pedidos, estoque, perguntas...). Os *agentes* trabalham
   em cima desse espelho. Isso reduz chamadas às APIs (rate limit) e deixa os
   agentes fáceis de testar.
2. **Toda escrita externa é uma `Ação`.** Um agente nunca "responde" uma
   pergunta: ele cria uma `Ação proposta` (`answer_question`, `send_message`,
   `update_price`, `update_listing`, `send_report`). O **ActionGateway** é o
   único código que executa ações, e ele:
   - verifica se o agente está em modo automático **e** se a ação passa nas
     regras (confiança, margem mínima, limite de variação de preço etc.);
   - senão, deixa a ação na fila esperando aprovação no painel;
   - em `DRY_RUN`, marca a ação como "executada (simulação)" sem chamar a API;
   - grava tudo no `audit_log`.
3. **Olist sem escrita, por construção.** O `OlistClient` não tem métodos de
   escrita, e o `ActionGateway` não tem nenhum tipo de ação que mire o Olist.
   Um teste automático garante isso.
4. **Fake por padrão.** Cada integração tem uma interface (`Protocol`) e duas
   implementações: real e fake. Uma fábrica escolhe com base em `DRY_RUN`.

### Ciclo de vida de uma Ação

```
proposta ──► aguardando_aprovacao ──► aprovada ──► executando ──► executada
    │                │                                  │
    │                └──► rejeitada / editada           └──► falhou (com tentativas)
    └──► (modo automático + regras OK) ──► aprovada (por "agente:<nome>")
```

---

## 3. Estrutura de pastas

```
painel-agentes/
├── CLAUDE.md
├── README.md
├── .env.example
├── Makefile
├── pyproject.toml
├── docker-compose.yml
├── Dockerfile
├── Caddyfile
├── alembic/                     # migrações do banco
├── docs/
│   ├── ARQUITETURA.md
│   └── IMPLANTACAO.md           # colocar no ar: servidor + domínio (Etapa 7)
├── app/
│   ├── main.py                  # cria o app FastAPI (processo web)
│   ├── worker.py                # inicia o APScheduler (processo worker)
│   ├── config.py                # leitura do .env (Pydantic Settings)
│   ├── core/
│   │   ├── db.py                # engine, sessão
│   │   ├── security.py          # senhas, sessão, CSRF, criptografia de tokens
│   │   ├── actions.py           # ActionGateway (único ponto de escrita externa)
│   │   ├── audit.py             # gravação no audit_log
│   │   ├── alerts.py            # criação e resolução de alertas
│   │   ├── ratelimit.py         # limitador de taxa por integração
│   │   └── money.py             # utilidades de dinheiro (Decimal, centavos)
│   ├── models/                  # tabelas SQLAlchemy (uma por domínio)
│   ├── integrations/
│   │   ├── base.py              # Protocols + fábrica real/fake
│   │   ├── oauth.py             # guarda/renova tokens criptografados
│   │   ├── olist/               # client.py (só leitura), fake.py, schemas.py
│   │   ├── mercadolivre/        # client.py, fake.py, schemas.py
│   │   ├── shopee/              # client.py (assinatura HMAC), fake.py, schemas.py
│   │   ├── whatsapp/
│   │   └── email/
│   ├── sync/                    # sincronizadores: API → banco
│   │   ├── olist_sync.py
│   │   ├── ml_sync.py
│   │   └── shopee_sync.py
│   ├── ai/
│   │   ├── client.py            # wrapper da Claude API: cache, custo, orçamento
│   │   ├── models.py            # qual modelo usar em cada tarefa
│   │   └── prompts/             # prompts versionados (.md)
│   ├── agents/
│   │   ├── base.py              # classe Agent: run(), métricas, registro
│   │   ├── questions.py         # 1 Respondedor de perguntas
│   │   ├── listings.py          # 2 Criador/otimizador de anúncios
│   │   ├── stock_watch.py       # 3 Vigia de estoque
│   │   ├── pricing.py           # 4 Monitor de preços
│   │   ├── after_sales.py       # 5 Pós-venda
│   │   ├── reviews.py           # 6 Avaliações e devoluções
│   │   ├── margin.py            # 7 Margem real
│   │   ├── daily_report.py      # 8 Relatório diário
│   │   └── nfe_check.py         # 9 Conferência de NF-e
│   ├── services/                # regras de negócio usadas por web e agentes
│   ├── fake_data/               # gerador de dados de simulação (seed)
│   └── web/
│       ├── routes/              # uma rota por seção do menu + auth + oauth callbacks
│       ├── templates/           # Jinja2 (base, componentes, páginas)
│       └── static/              # css, htmx, ícones
└── tests/
    ├── unit/
    ├── integration/             # com respx (HTTP simulado)
    └── conftest.py
```

---

## 4. Modelo de dados

Convenções: dinheiro em **centavos** (inteiro, colunas `*_cents`; nunca float); datas em UTC no banco,
exibidas em `America/Sao_Paulo`; `channel` ∈ {`ml`, `shopee`}; toda tabela tem
`id`, `created_at`, `updated_at`.

### 4.1 Acesso e configuração

| Tabela | Campos principais |
|---|---|
| `users` | email, nome, password_hash, papel (`admin`/`operador`), ativo, falhas_login, bloqueado_ate |
| `integration_accounts` | provider (`olist`/`ml`/`shopee`/`whatsapp`), nome_conta, external_id (seller_id/shop_id), access_token_enc, refresh_token_enc, expires_at, status (`ok`/`erro`/`desconectado`), last_ok_at, last_error |
| `store_settings` | chave/valor (JSON): tom das respostas, prazos de envio, garantia, horário do relatório, destinatários |
| `agents` | slug, nome, ativo, modo (`manual`/`automatico`), config (JSON validado por Pydantic por agente), last_run_at, last_status |

### 4.2 Espelho dos dados (vindos das APIs)

| Tabela | Origem | Campos principais |
|---|---|---|
| `products` | Olist | olist_id, sku, nome, descricao, ficha (JSON), custo, preco_base, ncm, imposto_estimado_pct, ativo |
| `stock_snapshots` | Olist | product_id, saldo, reservado, capturado_em |
| `listings` | ML/Shopee | channel, external_id, product_id (via SKU), titulo, preco, estoque_anuncio, status, url, comissao_pct |
| `listing_metrics` | ML/Shopee | listing_id, data, visitas, vendas, conversao |
| `orders` | Olist + canais | olist_id, channel, external_id, cliente_nome (abreviado), status_olist, status_kanban, total, frete_cobrado, frete_custo, taxas_marketplace, data_pedido |
| `order_items` | Olist | order_id, product_id, quantidade, preco_unit |
| `invoices` | Olist | order_id, olist_id, numero, serie, chave, situacao (`autorizada`/`rejeitada`/`pendente`...), emitida_em, link_pdf — **só leitura** |
| `questions` | ML/Shopee | channel, external_id, listing_id, texto, perguntado_em, status (`nova`/`proposta`/`respondida`/`humano`) |
| `conversations` / `messages` | ML/Shopee | order_id, channel, direcao (cliente/loja), texto, enviado_em |
| `claims` | ML/Shopee | order_id, tipo (reclamação/devolução/mediação), motivo, status, prazo_resposta |
| `reviews` | ML/Shopee | listing_id, nota, comentario, data |
| `returns` | ML/Shopee | order_id, motivo, status |
| `competitor_prices` | APIs permitidas | listing_id, fonte, preco_observado, observado_em |

### 4.3 Trabalho dos agentes

| Tabela | Campos principais |
|---|---|
| `agent_runs` | agent_id, inicio, fim, status, itens_processados, erro |
| `actions` | agent_id, tipo, alvo_tipo/alvo_id (pergunta, anúncio, pedido), payload (JSON), payload_original (antes de edição), confianca, motivo, status (ver ciclo), decidido_por, decidido_em, executado_em, resultado, dry_run |
| `price_rules` | product_id, margem_minima_pct, preco_min, preco_max, variacao_max_pct, auto_permitido |
| `margin_entries` | order_item_id, preco, taxas, frete, custo, impostos, lucro, margem_pct (cálculo guardado com a versão das fórmulas) |
| `alerts` | origem (agente/integração), severidade, titulo, detalhe, alvo, status (`aberto`/`resolvido`), resolvido_em |
| `insights` | agent_id, tipo (FAQ, problema recorrente, anúncio fraco), dados (JSON), semana |
| `reports` | tipo (diario/semanal/mensal), periodo, conteudo (JSON), pdf_path, enviado_para, enviado_em |
| `notifications` | canal (email/whatsapp), destino, status, erro |

### 4.4 Auditoria e custo de IA

| Tabela | Campos principais |
|---|---|
| `audit_log` | quando, ator (`user:<id>` ou `agent:<slug>`), evento, alvo_tipo, alvo_id, action_id, detalhes (JSON sem segredos), dry_run — **somente inserção** |
| `ai_usage` | quando, agent_id, tarefa, modelo, tokens_entrada, tokens_saida, tokens_cache, custo_estimado_brl, cache_hit |
| `ai_cache` | hash (modelo + prompt normalizado), resposta, criado_em, expira_em |

---

## 5. Integrações — pontos de atenção

(Será confirmado na documentação oficial no início da fase de cada uma.)

- **Olist ERP API v3:** OAuth 2.0 (código de autorização + refresh token).
  Leitura de produtos, estoque, pedidos, notas fiscais e contas a receber.
  Limite de requisições por minuto depende do plano contratado — o limitador
  será configurável.
- **Mercado Livre:** OAuth 2.0; access token de curta duração renovado pelo
  refresh token. Notificações por webhook (perguntas, pedidos, mensagens,
  reclamações) **e** varredura periódica como reforço. Webhook exige o painel
  acessível por HTTPS público (o VPS resolve; em dev usamos só varredura).
- **Shopee Open Platform v2:** cada chamada é assinada (HMAC-SHA256 com
  partner_key); tokens de curta duração com refresh. Exige app aprovado no
  portal de parceiros.
- **WhatsApp Cloud API:** mensagens iniciadas pela loja (relatório das 19h)
  precisam de **template aprovado** pela Meta; o resumo vai como variáveis do
  template, com link para o painel/PDF.
- **Monitor de preços (Agente 4) — risco de escopo:** não existe API oficial
  da Shopee para preço de concorrentes, e o acesso público à busca do ML foi
  restringido. O caminho oficial provável é usar os recursos do próprio ML
  para o vendedor (sugestões de preço / "preço para ganhar" dos seus anúncios)
  e, na Shopee, comparação com dados que a API devolve para a própria loja.
  Vou validar isso na Fase 7; se não houver fonte oficial suficiente, o agente
  funcionará com preço de referência informado manualmente. **Scraping está
  descartado.**

---

## 6. Os agentes no modelo

| # | Agente | Lê | Propõe ações | Agendamento padrão |
|---|---|---|---|---|
| 1 | Respondedor de perguntas | questions, products, stock, store_settings | `answer_question` (ou marca "humano") | a cada 5 min + webhook |
| 2 | Anúncios | products, listing_metrics, insights | `create_listing`, `update_listing` (nunca automático para publicar) | semanal |
| 3 | Vigia de estoque | stock_snapshots, order_items, listings | só alertas | a cada 30 min |
| 4 | Preços | competitor_prices, price_rules, margin | `update_price` (respeitando margem mínima) | 2× ao dia |
| 5 | Pós-venda | messages, claims, invoices | `send_message` | a cada 1 min |
| 6 | Avaliações e devoluções | reviews, returns | insights | semanal |
| 7 | Margem real | orders, order_items, products | margin_entries + alertas de prejuízo | a cada hora |
| 8 | Relatório diário | tudo | `send_report` | 19h diário; semanal/mensal |
| 9 | Conferência de NF-e | orders, invoices | só alertas | a cada 30 min |

Agentes 3, 7 e 9 **não usam IA** (são cálculos) — custo zero de tokens.

---

## 7. IA: custo sob controle

- `app/ai/models.py` define o modelo por tarefa. Padrão: **Haiku** para
  classificar perguntas, avaliar confiança e respostas curtas; **Sonnet** só
  para criar anúncios e análises semanais. Trocável pelo `.env`.
- Contexto mínimo: só os campos relevantes da ficha, as regras da loja e as
  últimas N mensagens da conversa.
- Prompt caching da API para a parte fixa (regras da loja + instruções).
- `ai_cache`: perguntas iguais/normalizadas reaproveitam a resposta.
- Teto diário (`AI_DAILY_BUDGET_BRL`): ao atingir, agentes de IA pausam e o
  painel mostra alerta. Gasto do dia sempre visível na Visão geral.
- Saída estruturada (JSON) com `confianca` e `motivo` — regra fixa em código
  força "humano" para desconto, negociação, assuntos fora da ficha ou
  confiança baixa, independentemente do que o modelo disser.

---

## 8. Fases

| Fase | Entrega |
|---|---|
| 0 | Esta proposta + `CLAUDE.md` ✅ |
| 1 | Base, banco, login, Visão geral, modo simulação com dados falsos ✅ |
| 2 | Olist (OAuth, somente leitura) + painel com dados reais ✅ |
| 3 | ML + Shopee + Agente 1 com aprovação manual |
| 4 | Agentes 3, 9 e 7 ✅ |
| 5 | Agente 8 (WhatsApp/e-mail) — e-mail ✅; WhatsApp e PDFs a seguir |
| 6 | Agente 5 (Pós-venda) ✅ |
| 7 | Agentes 2, 4 e 6 — Preços, Avaliações e Anúncios prontos (em teste) |
| 8 | Revisão de segurança, testes, Docker, guia do VPS |

---

## 9. Decisões tomadas com o usuário

1. **Usuários:** por enquanto só dois (o usuário e o dono), ambos `admin`. O
   campo `role` já existe para operadores no futuro.
2. **Olist:** fonte do estoque e do custo dos produtos usado no lucro. O limite
   de requisições da API será configurável (plano não informado).
3. **Apps de desenvolvedor:** já existem no Mercado Livre e na Shopee.
4. **Impostos:** regime **Lucro Real**; a margem usa **uma alíquota efetiva
   única** sobre o valor da venda (`store_settings.tax_rate_pct`), informada
   pela contabilidade. Na simulação usamos 12% só como exemplo.
5. **Domínio:** ainda não há. Até a Fase 8 tudo roda local; para produção será
   preciso um domínio/subdomínio com HTTPS (OAuth e webhooks exigem).

## 10. Tabelas criadas na Fase 1

`users`, `integration_accounts`, `store_settings`, `agents`, `agent_runs`,
`products`, `stock_snapshots`, `orders`, `order_items`, `questions`, `alerts`,
`audit_log`, `ai_usage`. As demais (seção 4) entram nas fases em que forem
usadas, cada uma com sua migração.

Registros criados pela simulação têm `is_demo = true`; a simulação só apaga
esses registros e se recusa a rodar com `DRY_RUN=false` ou com conta real
conectada.

## 11. Fase 2 — Olist (somente leitura)

Documentação oficial consultada em 06/11/2026: especificação OpenAPI
"Olist ERP API v3" 3.1 (`api.tiny.com.br/public-api/v3/swagger/swagger.json`)
e os guias de autenticação e limites em `api-docs.erp.olist.com`.

- **Conexão:** OAuth 2 (código de autorização) em `accounts.tiny.com.br`,
  com `state` anti-falsificação. Tokens criptografados em
  `integration_accounts`. Token de acesso: 4 h; refresh token: 1 dia.
- **Cliente** (`app/integrations/olist/client.py`): só GET, com limitador
  guiado pelos cabeçalhos `X-RateLimit-*`, novas tentativas com espera
  crescente (erros 5xx/rede) ou espera do reset (429) e renovação do token
  em caso de 401. Um teste lê o código e falha se aparecer qualquer escrita.
- **Sincronização** (`app/sync/olist_sync.py`), a cada `OLIST_SYNC_MINUTES`
  no worker: produtos (custo médio ou preço de custo) → estoque (fotografias
  em `stock_snapshots`) → pedidos (lista + detalhe de cada pedido alterado) →
  notas fiscais (janela de 7 dias). Depois da primeira vez, só o que mudou.
  Falha → conta "Com erro" + alerta único; recuperou → alerta resolvido.
- **Mapeamento das situações do pedido no quadro:** Aberto/Aprovado/Preparando
  envio → A separar; Faturado/Pronto para envio → Embalado; Enviado/Entregue →
  Enviado; Dados incompletos/Não entregue/Em devolução/desconhecida → Com
  problema; Cancelado → fora do quadro e do faturamento.
- **Canal:** pelo nome da integração de e-commerce do pedido no Olist
  (Mercado Livre, Shopee ou "Outros").
- **Margem:** o Olist não informa a taxa do marketplace; até a Fase 3 a margem
  não a inclui e o painel avisa. A alíquota de impostos é editável em
  "Contas conectadas".
- **Dados pessoais:** do cliente guardamos só primeiro nome + inicial.
- Tabelas novas: `invoices`, `sync_runs`. Pedidos passam a ser únicos por
  `olist_id`.

## 12. Fase 3 — etapa 1: Mercado Livre (leitura)

Documentação oficial consultada em 06/11/2026 via busca (o portal
developers.mercadolivre.com.br recusa leitura automática): autenticação e
autorização, gerenciamento de perguntas e respostas, gerenciamento de vendas
e packs.

- **Conexão:** OAuth 2 com **PKCE (S256)** e `state`. O Mercado Livre exige
  redirect HTTPS público: usamos uma página estática no GitHub Pages
  (`alyssonov/painel-retorno`) que só repassa `?code&state` para
  `http://localhost:8000/integracoes/mercadolivre/retorno`. O código sozinho
  não serve para nada sem o client secret e o code_verifier (que ficam no
  painel). Na Fase 8, com domínio próprio, essa página deixa de ser usada.
- **Tokens:** acesso de 6 h; refresh token de uso único (sempre guardamos o
  último). Renovação com trava por integração (`app/integrations/oauth.py`),
  compartilhada com o Olist.
- **Base de leitura comum** (`app/integrations/http.py`): só GET, novas
  tentativas, 429 e 401 tratados. Escritas ficarão em módulos separados,
  chamados apenas pelo ActionGateway.
- **Sincronização** (`app/sync/ml_sync.py`, a cada `ML_SYNC_MINUTES`):
  reputação (`/users/me`) → perguntas (`/questions/search`, não respondidas +
  recentes; títulos via `/items`) → taxas (`/orders/search`, `sale_fee` ×
  quantidade, somadas por pacote) gravadas em `marketplace_fees` e aplicadas
  aos pedidos do Olist pelo número do pedido/pacote — também quando o pedido
  chega no Olist depois.
- **Partes comuns de sincronização** em `app/sync/common.py` (execução única,
  alerta único por integração, cursores).
- Tabela nova: `marketplace_fees`.
- **A conferir no primeiro uso real:** se a soma `sale_fee × quantidade`
  bate com a tarifa mostrada na tela de vendas do Mercado Livre.

## 13. Fase 3 — etapa 2: Agente 1 (Respondedor de perguntas)

- **IA** (`app/ai/`): `models.py` define modelo e esforço por tarefa
  (respostas: `claude-haiku-5-5`, esforço `low`; anúncios/análises:
  `claude-sonnet-5-5`) e os preços para estimar custo. `client.py` faz toda
  chamada: teto diário → cache (`ai_cache`, 7 dias) → SDK oficial com saída
  JSON por esquema (`output_config.format`) e `cache_control` no prompt fixo →
  registro em `ai_usage`. Recusa do modelo → pergunta vai para uma pessoa.
- **ActionGateway** (`app/core/actions.py`): `propose` → `approve`
  (opcionalmente editado) / `reject`; executa só aprovadas; `DRY_RUN` →
  status `simulada` sem chamar nada; falha no envio → `falhou` (pode tentar de
  novo); tudo no `audit_log`. Os módulos de escrita (ex.:
  `mercadolivre/writes.py`, `POST /answers`) só são importados aqui — um
  teste lê o código e garante.
- **Agente** (`app/agents/questions.py`): regras fixas antes da IA
  (desconto/negociação → pessoa, sem gastar IA); contexto mínimo (ficha do
  anúncio, trecho da descrição, estoque do Olist pelo SKU do anúncio, regras
  da loja); resposta com `confianca` e `assunto`; confiança baixa, assunto
  delicado ou dado de contato → "Precisa de você". Modo automático aprova só
  confiança alta. Máx. 15 perguntas por rodada, a cada
  `AGENT_QUESTIONS_MINUTES`.
- **Painel**: `/perguntas` (fila com Aprovar / Editar / Responder eu mesmo /
  Tirar da fila, e "Respondidas hoje") e `/agentes` (ativar/pausar, manual/
  automático, regras das respostas, métrica do dia, gasto de IA).
- Tabelas novas: `actions`, `ai_cache`.

## 14. Fase 4 — Vigia de estoque, Conferência de NF-e e Margem real

Sem IA. Os três só leem e criam/resolvem alertas.

- **Alertas** (`app/core/alerts.py`): cada agente informa a lista de alertas
  que valem agora (por chave); `sync_alerts` cria, atualiza e resolve — sem
  duplicar. Os agentes não rodam sem conta real conectada (`has_real_data`).
- **Regras por agente** (`app/agents/config.py`): valores padrão e limites;
  salvas em `agents.config` pela página Agentes.
- **Anúncios do Mercado Livre** (`listings`, só leitura): `GET
  /users/{id}/items/search` (modo `scan` acima de 1000) + `/items?ids=`, uma
  linha por variação, ligadas ao produto do Olist pelo SKU. Relidos de hora
  em hora. Anúncios Full (`logistic_type=fulfillment`) não entram na
  comparação de estoque.
- **Vigia de estoque** (`agents/stock_watch.py`, `services/stock.py`):
  disponível = saldo − reservado do Olist; média diária na janela; dias
  restantes; esgotado / acabando / divergência; até 8 alertas + 1 resumo.
- **Conferência de NF-e** (`agents/nfe_check.py`): usa a situação do pedido
  no Olist, o `idNotaFiscal` do pedido (nova coluna `orders.invoice_olist_id`)
  e as notas lidas (`invoices`). Nota "ok" = situações 2, 6, 7, 8.
- **Margem real** (`services/margin_report.py`, `agents/margin.py`): taxa,
  frete e imposto do pedido rateados entre os itens pelo valor; calculado na
  hora (sem tabela `margin_entries`, desnecessária neste volume).
- Páginas: `/estoque-precos` e `/margem`.

## 15. Fase 5 — Relatório diário (e-mail)

- **Envio interno** (`app/notify/email.py`): SMTP com STARTTLS (Gmail com
  senha de app), texto + HTML. Só para a loja; clientes nunca passam por aqui.
- **Relatório** (`app/reports/daily.py`): números do dia (margem pelo
  `margin_report`, comparação com ontem no mesmo horário, canais, mais
  vendidos, perguntas, alertas abertos, resumo de cada agente, gasto de IA),
  renderizados em texto e HTML (estilos inline, padrão de e-mail). Sem IA.
- **Agendamento**: o worker confere a cada 10 min; envia se já passou do
  `hora_envio` (regra do agente, padrão 19) e o de hoje ainda não saiu.
  Tabela `reports` (único por tipo + dia) impede duplicidade; falha → alerta
  e nova tentativa a cada 30 min; envio de teste é registrado à parte
  (`kind=teste`).
- **Página** `/relatorios`: destinatários (`store_settings.report_recipients`),
  envio de teste, histórico e prévia em `/relatorios/previa` (única rota com
  CSP que permite estilos inline, exibida só dentro do painel).

## 16. Alerta de despacho e Termômetro da reputação (extras da Fase 4)

- **Envios** (`shipments`, só leitura): na leitura das vendas do Mercado Livre
  anotamos o `shipping.id` de cada pedido; de 15 em 15 min o painel consulta
  `GET /shipments/{id}` (situação e tipo logístico) e, para os que esperam
  despacho, `GET /shipments/{id}/sla` (`expected_date` = prazo limite).
  Envios já despachados deixam de ser consultados. Full fica de fora.
- **Agente `despacho`**: atrasado → urgente; vence dentro de `horas_aviso` →
  atenção; até 10 alertas + resumo.
- **Reputação**: `GET /users/me` → `seller_reputation.metrics` (claims,
  delayed_handling_time, cancellations; taxa e período) guardados em
  `integration_accounts.extra.reputation_metrics`.
- **Agente `reputacao`**: limites do verde configuráveis (a documentação
  oficial traz tabelas diferentes entre páginas/países; padrões da tabela MLB:
  reclamações 2%, atrasos 10%, cancelamentos 1,5%); aviso a partir de 80% do
  limite, urgente acima dele.

### 16.1 Correções após o primeiro uso real (54 enviados × 44 "prazo venceu")

- Um envio com erro na consulta (ex.: 403) descartava a atualização de todos
  os outros; agora cada envio é lido isoladamente e o erro é só registrado.
- "Saiu" passa a valer pelo Mercado Livre **ou** pela situação do pedido no
  Olist (Enviado/Entregue) — `services.dashboard.is_shipped`.
- `shipments.shipped_at` guarda quando o pacote saiu (`status_history.date_shipped`);
  a coluna "Enviado" mostra tudo que saiu hoje, mesmo com prazo em outro dia.
- Coleta (`cross_docking`): depois de coletado o envio continua `ready_to_ship`;
  só o substatus muda (`picked_up`, `in_hub`, `in_packing_list`...). Esses
  substatus contam como "saiu da loja" (`mapping.left_the_store`), e a hora vem
  do `substatus_history` (diagnóstico real de 10/11/2026).
- Vendas podem ter prazo de despacho 5+ dias depois da compra: a cada 15 min a
  busca de vendas volta 15 dias (`SHIPMENTS_WINDOW_DAYS`) para achar os envios.

---

## 17. Fase 6 — Agente 5 (Pós-venda)

Documentação oficial consultada em 10/11/2026: mensagens-post-venda,
mensagens-pendentes, mensagens-bloqueadas e gerenciar-reclamacoes
(developers.mercadolivre.com.br/pt_br/...).

**Leitura** (`app/sync/ml_postsale.py`, dentro da sincronização do ML):
- `GET /messages/unread?role=seller&tag=post_sale` a cada 5 min; cada pacote
  com novidade é lido em `GET /messages/packs/{pack}/sellers/{seller}` **sempre
  com `mark_as_read=false`** (sem isso o ML marcaria como lidas).
- A cada 15 min reconfere as conversas que esperam resposta (para saber se
  alguém respondeu direto no Mercado Livre — aí a sugestão sai da fila).
- Reclamações: `GET /post-purchase/v1/claims/search` (players.user_id +
  role=respondent + status=opened), `/detail` e `/affects-reputation` só quando
  a reclamação muda. As que somem da busca viram "closed".
- Tabelas: `conversations`, `conversation_messages`, `claims` (migração 0009).
  Os textos ficam só no banco, nunca nos logs.

**Agente 5** (`app/agents/postsale.py`, a cada 5 min no worker):
- Conversa com a última mensagem do comprador → sugestão de resposta (Haiku,
  esforço baixo, até 300 caracteres; contexto: itens do pedido, situação do
  envio, nota emitida ou não, regras da loja e só as últimas 6 mensagens — sem
  nome, endereço ou documento do comprador).
- Vai direto para uma pessoa, sem gastar IA: reclamação aberta no pedido ou
  mensagem que fala de troca, devolução, defeito, cancelamento, reembolso.
- Depois da IA, vai para uma pessoa: confiança baixa, assunto delicado, dado
  de contato na resposta.
- Reclamações: só alertas na faixa "O que pede atenção" (vermelho se a loja
  precisa agir e o prazo é < 24 h ou afeta a reputação). Resolver reclamação
  continua no Mercado Livre — o painel não envia nada nelas.

**Envio** (`ActionGateway` → `MLWriter.send_message`): `POST
/messages/packs/{pack}/sellers/{seller}?tag=post_sale` com `to.user_id` = ID do
Agente de Mensageria do Brasil (3037675074, regra do ML desde 02/02/2026),
até 350 caracteres, sem CRLF. 202 = em revisão pelo ML. Conversa bloqueada
(mediação, prazo, cancelada...) não envia. DRY_RUN → "simulada".

---

## 18. Sugestão de compra (extra, depois da Fase 6)

`app/services/purchase.py`, sem IA (custo zero), mostrada em "Estoque e
preços" e baixada como planilha (`/estoque-precos/sugestao-de-compra.csv`,
separador `;` e BOM para abrir certo no Excel).

- comprar = vendas/dia × (prazo do fornecedor + dias de cobertura) − disponível.
- "Comprar já" se o estoque acaba antes de a compra chegar; "esta semana" se
  acaba até 7 dias depois disso. Regras editáveis no Vigia de estoque
  (`prazo_fornecedor_dias`, padrão 10; `cobertura_dias`, padrão 30).
- Custo estimado = custo do produto no Olist. Pedidos de compra já feitos ao
  fornecedor não entram na conta (o Olist é só lido).

## 19. Produtos parados e histórico de vendas (extra)

- **Histórico** (`sync_history` em `app/sync/olist_sync.py`): depois da 1ª
  leitura, cada rodada do Olist importa uma semana de pedidos antigos
  (`GET /pedidos?dataInicial=..&dataFinal=..`, filtros do swagger oficial),
  no máximo 150 detalhes por rodada, até `OLIST_HISTORY_DAYS` (padrão 120).
  Pedidos já guardados são pulados. Cursor `historico_ate` na conta.
  Falha aqui não derruba a leitura normal.
- **Produtos parados** (`app/services/idle.py`, sem IA): com estoque e sem
  venda há `dias_sem_venda` (padrão 60) → "Parado"; vende, mas o estoque dura
  mais de `excesso_dias` (padrão 180) → "Estoque demais". Dinheiro empatado =
  disponível × custo do Olist. Enquanto o histórico não cobre o período, a
  página avisa que um produto pode aparecer como parado sem estar.

## 20. Curva ABC (extra)

`app/services/abc.py`, sem IA. Página `/margem/curva-abc` (botão na Margem
real) e planilha `/margem/curva-abc.csv`. Usa o cálculo por produto da Margem
real (`margin_report`). Períodos 30/90/120 dias; critério faturamento ou lucro
real. Classe A = produtos que somam os primeiros 80%, B = até 95%, C = o resto
(no critério lucro, quem deu prejuízo fica em C). Enquanto o histórico do Olist
não cobre o período, a página avisa. Barra do acumulado com `<progress>`
(sem estilo inline, por causa da CSP).

## 21. Previsão de recebimentos (extra)

- Diagnóstico real (11/11/2026): o pedido do ML traz os pagamentos (id,
  status, valor, aprovação) mas não a liberação; o **Mercado Pago**
  (`GET /v1/payments/{id}`, mesmo token do ML) traz `money_release_date`,
  `money_release_status` e `transaction_details.net_received_amount`.
  Liberação observada ~28 dias depois da venda.
- `app/sync/ml_payments.py`: os pagamentos são gravados a partir da lista de
  vendas que a sincronização já lê (sem chamada extra); na 1ª vez lê 35 dias
  de vendas. O Mercado Pago completa data e valor líquido, até 120 por rodada;
  pendentes são reconferidos a cada 6 h (a cada 1 h quando faltam ≤ 2 dias).
  Recusa do Mercado Pago nunca desconecta o Mercado Livre.
- Tabela `payments` (migração 0010). `app/services/receivables.py` agrupa por
  dia (fuso da loja). Página `/margem/recebimentos`.
- Contas a receber do Olist (`GET /contas-receber`, só leitura) ficaram só no
  diagnóstico (`python tarefas.py diagnostico-recebimentos`).

## 22. Gráficos (extra)

`app/services/charts.py` + `partials/bar_chart.html`: SVG gerado no servidor
(sem biblioteca de terceiros nem estilo inline, por causa da CSP). Página
`/margem/graficos` (30 ou 90 dias): faturamento por dia e lucro real por dia em
**gráficos separados** (uma escala cada; nunca dois eixos). Barras ≤ 24px com
ponta arredondada de 4px, grade discreta, dica ao passar o mouse/focar (JS em
`app.js`) e tabela com os mesmos números. Cores validadas com o validador da
skill de visualização: azul `#2a78d6`, prejuízo em vermelho `#e34948` (abaixo
do zero e com o texto "prejuízo" na dica — nunca só a cor).

## 23. Lucro real com o valor recebido (regra do dono, 11/11/2026)

No Mercado Livre o lucro passa a ser **valor recebido − custo do Olist −
impostos**, onde valor recebido = soma dos `net_received_amount` dos
pagamentos aprovados da venda no Mercado Pago (o mesmo número do "detalhe da
venda"). Coluna `orders.net_received_cents` (migração 0011), preenchida por
`ml_payments.link_net_received` (depois da leitura do Mercado Pago e depois
da leitura de pedidos do Olist). Só é preenchida quando todos os pagamentos
aprovados da venda têm o líquido. `order_margin` reparte o que foi descontado
em taxa (comissão `sale_fee`) e "frete e tarifas" (o resto). Sem o valor
recebido, a venda conta como "taxa e frete ainda não conferidos" na Margem
real (antes o frete vinha do campo informativo `valorFretePagoEmpresa` do
Olist, que costuma vir zerado nas vendas do ML — lucro inflado).

**Atualização (27/11/2026, regra do dono):** lucro de cada venda = valor
recebido (ML: Mercado Pago; Shopee: `escrow_amount` do `get_escrow_detail`)
− custo do Olist − impostos − **outros custos por venda** (embalagem, etiqueta;
valor médio fixo em Contas conectadas, chave `other_costs_cents`) −
**publicidade da venda**. O Mercado Livre não informa o custo de anúncio por
venda, só por campanha e dia: `app/services/ads_allocation.py` divide o gasto de
cada campanha no dia entre as vendas do ML do mesmo dia com produto anunciado
nela (Ad Group → anúncio MLB → `listings` → produto/SKU), na proporção do valor;
o que não casar vai para todas as vendas do ML do dia. Fica em
`orders.ads_cost_cents` (migração 0027), refeito a cada leitura da publicidade
(15 dias; 90 na primeira) e para hoje/ontem a cada sincronização do ML. O DRE
desconta essa parte no lucro das vendas e deixa nas despesas só o gasto de dias
sem venda ("Mercado Ads sem venda no dia").
**Shopee Ads (30/11/2026):** `app/sync/shopee_ads.py` lê
`v2.ads.get_all_cpc_ads_daily_performance` (loja toda, por dia) a cada 3 h e grava
em `ad_daily` com `channel="shopee"` (migração 0030); o gasto do dia vai para as
vendas da Shopee do mesmo dia, pelo valor. Publicidade mostra os dois canais.

**Venda ainda não conferida (27/11/2026):** em vez de taxa zero, `order_margin`
estima o que o marketplace fica com o % real das vendas conferidas do mesmo canal
nos últimos 60 dias (mínimo 10 vendas; senão 25%, `FALLBACK_RATE`). A diferença
entra em "frete e tarifas" e fica marcada em `MarginResult.estimated_cents`; a
página Lucro real mostra quanto cada marketplace ficou (todas × só conferidas).

## 24. Fase 7 — Agente 4 (Preços)

- **Leitura** (`app/sync/ml_prices.py`, a cada 12 h dentro da sincronização do
  ML): `GET /suggestions/user/{id}/items`, `GET /suggestions/items/{id}/details`
  e `GET /pricing-automation/users/{id}/items` (documentação oficial consultada
  em 11/11/2026). Diagnóstico real (`python tarefas.py diagnostico-precos`):
  76 anúncios com referência; `costs` (selling_fees, shipping_fees)
  correspondem ao PREÇO SUGERIDO (ex.: 7,39 = 12% de 61,62); `current_price`
  é o preço de venda (com promoção) e pode diferir do cadastrado. Tabela
  `price_references` (migração 0012).
- **Agente** (`app/agents/prices.py`, de hora em hora, sem IA): lucro num preço
  p = p − p×(taxa/sugerido) − frete − custo do Olist − imposto(p). Acima da
  concorrência → baixar para a referência se a margem ≥ mínima (padrão 15%);
  senão, o menor preço que mantém a margem; senão, só informa ("concorrência
  abaixo do seu custo"). Abaixo da concorrência → sugere subir. Ficam de fora:
  automatização do ML, anúncios com variações e em promoção.
- **Escrita**: Ação `mudar_preco` → `MLWriter.update_price` (`PUT /items/{id}`
  com `price`), só pelo ActionGateway. Aviso (`warnings`) ou preço diferente na
  resposta = falha. No automático, só aprova sozinho mudanças ≤
  `variacao_maxima_pct` (padrão 10%).
- **Painel**: "Estoque e preços" → Sugestões de preço (Aprovar com preço
  editável / Descartar) e a lista "Anúncios em que baixar o preço não compensa".

## 25. Fase 7 — Agente 6 (Avaliações e devoluções)

- **Leitura** (`app/sync/ml_reviews.py`, a cada 24 h): `GET /reviews/item/{id}`
  (média, estrelas; guarda só as avaliações de 1–3 estrelas dos últimos 180
  dias, sem nome de quem escreveu) e o histórico de reclamações de 90 dias
  (`claims/search` com `range=date_created:after:<data com milissegundos>`)
  + explicação de cada motivo (`/claims/reasons/{id}`, cache em
  `claim_reasons`). Tabelas `item_ratings`, `product_reviews`,
  `claim_reasons`, `product_insights` (migração 0013).
- **Cálculo** (`app/services/quality.py`, sem IA): por produto — unidades,
  reclamações por grupo (PDD = defeito/diferente, PNR = não recebido; cancelamentos
  não contam), taxa = reclamações ÷ unidades, nota média ponderada.
  Limitação: em vendas de carrinho o Olist guarda o número do pacote e a
  reclamação aponta a venda — essas podem ficar sem produto.
- **Agente** (`app/agents/reviews.py`, de hora em hora, só avisa): alertas de
  taxa ≥ 5% (com ≥ 2 reclamações) ou nota < 4,0 (≥ 5 avaliações). Para quem
  acumula ≥ 2 avaliações negativas ou ≥ 2 reclamações de defeito, a IA
  (tarefa `analise_avaliacoes`, até 5 produtos por rodada, no máximo 1 vez por
  semana por produto, cache por conteúdo) resume o que se repete e sugere ações.
- **Painel**: Pós-venda → "Avaliações e devoluções por produto".

## 26. Fase 7 — Agente 2 (Anúncios)

- **Leitura** (`app/sync/ml_listing_quality.py`, 1×/semana): `GET
  /item/{id}/performance` (nota 0–100, nível Básica/Satisfatória/Profissional,
  regras PENDING com label/link oficial do ML) + `GET /items/{id}`
  (sold_quantity). Só guarda links que começam no domínio do Mercado Livre.
  Tabela `listing_quality` (migração 0014).
- **Agente** (`app/agents/listings.py`, de hora em hora): anúncios com nota <
  70, os que mais vendem primeiro; até 3 por rodada e 10 por semana (regras);
  30 dias sem voltar ao mesmo anúncio depois de aprovar/descartar. IA
  (tarefa `melhorar_anuncio`, Sonnet): descrição em texto simples só com a
  ficha técnica e regras da loja; título só se `sold_quantity == 0`
  (regra do ML). Dado de contato → sugestão descartada.
- **Escrita**: Ação `melhorar_anuncio` NUNCA é aprovada sozinha (nem no
  automático). Executor confere `sold_quantity` na hora; `PUT
  /items/{id}/description?api_version=2` e, se permitido, `PUT /items/{id}`
  com `title`. Texto limpo de emojis e `< >`.
- **Painel**: menu **Anúncios** — sugestões (descrição/título editáveis,
  descrição atual para comparar) e a tabela de qualidade com o que o ML pede.

## 27. Precificação — calculadora (etapa 1 do plano; formato da NorteUp)

- `app/services/pricing_calc.py` (sem IA): taxa = função do preço
  (`flat_fee`, `band_fee` por faixa); `price_for` repete até a taxa do preço
  calculado coincidir com a usada (faixas) e garante a meta depois de desconto
  e final ,90 (o desconto vale sobre o preço anunciado; taxas e impostos sobre o
  que o comprador paga). Custos: imposto, anúncios, afiliados, rateio % ou R$.
- `app/services/marketplace_fees.py`: Mercado Livre pela API oficial
  `GET /sites/MLB/listing_prices` (gold_special/gold_pro, `logistic_type` mais
  usado pela loja + `shipping_mode=me2`, categoria do anúncio quando há
  produto; cache por preço; falha → % de reserva marcada como estimativa).
  Shopee/TikTok: tabela por faixa em `store_settings["marketplace_fees"]`,
  editável em `/precificacao/taxas` (padrões de fontes públicas de 2026, com
  links e aviso de divergência).
- Histórico: tabela `pricing_simulations` (migração 0015), 10 por pessoa;
  testar preço no simulador não duplica. Página `/precificacao` (GET, sem
  alterar nada externo).

## 28. Etapa 3a — Multiempresa (decisão A4, 26/11/2026)

- Tabela `companies`; a loja instalada é a **empresa nº 1** ("Minha loja"). A
  migração 0016 liga todo dado existente a ela (nada é apagado).
- Toda tabela de dados usa a mistura `CompanyScoped` (`app/models/company.py`):
  coluna `company_id` + índice. Unicidades passaram a valer **por empresa**
  (ex.: o mesmo SKU pode existir em duas empresas).
- Fora da mistura: `users` (tem `company_id`, mas o login procura o e-mail em
  todas as empresas — o e-mail é único no sistema), `ai_cache` (compartilhado:
  só guarda respostas de IA para entradas idênticas) e `companies`.
- `app/core/tenant.py`: a sessão do banco guarda a empresa
  (`session.info["company_id"]`). Toda consulta (select/update/delete, inclusive
  `get()` e relacionamentos) recebe o filtro da empresa; registro novo recebe a
  empresa sozinho; gravar registro de outra empresa gera `CrossCompanyWrite`.
  No painel, `current_user` define a empresa do usuário logado. Sem definição
  (worker, comandos), vale a empresa padrão — quando houver várias lojas
  (etapa 8), o worker vai percorrer as empresas com uma sessão para cada.
  Consulta de todas as empresas só com `.execution_options(all_companies=True)`.
- **Migrações no SQLite:** alterar tabela = recriar e copiar. Com as chaves
  estrangeiras ligadas, apagar a tabela antiga apagava em cascata as linhas
  filhas. `alembic/env.py` desliga as chaves durante a migração e confere a
  integridade (`PRAGMA foreign_key_check`) no fim.
- **Cópia de segurança automática:** antes de aplicar migração pendente, o
  `tarefas.py iniciar/atualizar` copia o banco para `data/backups/` (últimas 10;
  `python tarefas.py backup` faz uma cópia a qualquer hora).

## 29. Etapa 3b — Papéis, permissões e tela Equipe

- `app/core/permissions.py`: 9 permissões (ver painel, ver financeiro, aprovar
  atendimento, aprovar preços e anúncios, usar precificação, configurar agentes,
  configurar a loja, gerenciar equipe, ver histórico) e 5 papéis prontos
  (Administrador, Gerente, Atendimento, Financeiro, Operação). Permissões
  marcadas à mão (`users.permissions`, migração 0017) substituem as do papel;
  o administrador tem sempre todas.
- **Conferência no servidor:** `current_user` consulta `ROUTE_RULES` (uma tabela
  única endereço → permissão) em TODA requisição; sem permissão → página 403
  amigável. Endereço sem regra exige "ver o painel". Um teste percorre todas as
  rotas do app para garantir que nenhuma fica sem regra.
- O menu mostra só o que a pessoa pode abrir (mesmas regras); a Visão geral
  esconde lucro e margem de quem não vê o financeiro (`can()` nos templates).
- **Equipe** (`/equipe`): adicionar pessoa (senha provisória), mudar papel,
  personalizar permissões, desativar, redefinir senha (derruba as sessões
  abertas). Travas: só pessoas da mesma empresa; ninguém se desativa nem tira de
  si "gerenciar equipe"; sempre fica ao menos uma pessoa ativa que gerencia a
  equipe. Mudanças vão para o `audit_log` com "antes" e "depois" (a senha nunca).

## 30. Etapa 3c — Histórico com "antes → depois"

- `audit.changes(antes, depois)` grava só o que mudou, no formato
  `{"antes": {...}, "depois": {...}}` (chaves proibidas, como senha e token,
  nunca entram). Usado em: equipe, alíquota, regras da loja e dos agentes,
  ligar/pausar e modo dos agentes, tabela de taxas, destinatários do relatório
  (e-mails mascarados) e aprovação com edição (texto sugerido → texto enviado).
- Tela **Histórico** (`/historico`, permissão "ver o histórico"): lista o
  `audit_log` da empresa com filtros por período, quem (pessoa, agentes,
  sistema), tipo de acontecimento e registro (`?registro=pergunta:55`), 50 por
  página, com os rótulos em português e a tabela "campo: antes → depois". Só
  leitura — o `audit_log` continua só de inserção.

## 31. Etapa 4a — Central de pedidos e lista de separação

- `app/services/orders.py` (só leitura). Situação de cada pedido combinando o
  Olist (`kanban_status`) com o envio do Mercado Livre (`shipments`): a enviar,
  atrasado (prazo de despacho vencido), enviado (saiu: enviado ou coletado/no
  centro), entregue, Full, com problema, cancelado.
- `/pedidos`: filtros por período (data da venda), marketplace, situação e busca
  (nº do pedido ML/Shopee ou Olist, produto, SKU, cliente abreviado); 50 por
  página; soma das vendas sem cancelados; link para "Conferir a venda" só para
  quem vê o financeiro. `/pedidos.csv`: a mesma lista em planilha (separador ;).
- `/pedidos/separacao`: o que precisa sair até o fim de hoje + atrasados, somado
  por SKU, com estoque do Olist (avisa falta) e os números dos pedidos; botão
  Imprimir (CSS de impressão esconde menu e faixas). Pedido sem prazo do
  marketplace entra se estiver "a separar"/"embalado" no Olist há até 7 dias.
- Etiquetas de envio: ficam para depois de consultar a documentação oficial de
  etiquetas do Mercado Livre e da Shopee.

## 32. Etapa 4b — Cadastro complementar de produtos (decisão A2)

- Tabela `product_extras` (migração 0018), uma linha por produto: fornecedor,
  código no fornecedor, **custo do Onix** (com data), estoque mínimo, prazo do
  fornecedor, local na loja, **compatibilidade com motos** (lista de
  marca/modelo/anos) e observações. Fica só no Gerente do Ano: o Olist não
  recebe nenhuma escrita e o lucro real continua usando o custo do Olist.
- Compatibilidade em texto simples, uma moto por linha ("Honda CG 160
  2016-2024"); `parse_compatibility` reconhece as marcas comuns (inclusive de
  duas palavras) e recusa linhas que não entende — nada é salvo pela metade.
- `/produtos`: busca por nome, SKU **ou moto**; filtros sem compatibilidade,
  abaixo do mínimo, custo do Onix ≠ Olist (> 5%), sem fornecedor; planilha.
  `/produtos/{id}`: dados do Olist + formulário do complemento.
- Planilha (`/produtos/planilha`, modelo em `/produtos/modelo.csv`): CSV com ;
  ou , (UTF-8 ou Windows), cabeçalhos flexíveis; só as colunas preenchidas
  mudam; SKU desconhecido e valor inválido são relatados. Serve para a planilha
  de custos do Onix (PENDENCIAS B2) enquanto não há integração.
- Permissão nova **editar_produtos** (Gerente e Operação já têm); custo só para
  quem vê o financeiro (inclusive na planilha). Toda mudança vai para o
  histórico com antes → depois (`produto.cadastro_alterado`).
- A lista de separação mostra o local da prateleira do complemento.

## 33. Etapa 4c — Preços em massa e aprovação em lote

- `/precificacao/massa` (permissão **aprovar preços e anúncios**). Regras:
  preço para uma margem, reajuste em % (sobre o preço cadastrado) ou ir para a
  referência do ML; opção de final ,90; busca por título, MLB ou SKU.
- A prévia (`app/services/bulk_pricing.py`) usa a mesma conta do agente de
  Preços (taxa da referência oficial do ML, frete, custo do Olist, imposto) e
  mostra preço e lucro atual → novo. Ficam bloqueados: automatização do ML,
  variações, promoção, sem custo. Avisos (prejuízo, abaixo da margem mínima dos
  agentes, mudança > 30%) vêm desmarcados.
- "Criar mudanças" recalcula tudo no servidor (não confia nos números da tela)
  e cria Ações `mudar_preco` (tópico "massa") no ActionGateway, substituindo a
  proposta pendente do mesmo anúncio. Nada é enviado nesse passo.
- "Aprovar/Descartar marcadas" decide até 100 propostas por vez, uma a uma pelo
  ActionGateway (`approve`/`reject`), com commit a cada uma: se o ML falhar no
  meio, as anteriores ficam registradas. No modo simulação viram "simulada".
- Ações em massa de anúncios (pausar, reativar, editar texto) ficam para depois
  de consultar a documentação oficial dessas operações.

## 34. Precificação — calculadora "Saia do Prejuízo" (26/11/2026)

- A calculadora da tela Precificação foi trocada pela que o dono criou
  ("Saia do Prejuízo"), adaptada à identidade do painel (tokens dos dois temas,
  cores da barra em `--sdp-k1..k6`, sem fontes externas, sem script inline:
  `app/web/static/js/calculadora.js`, carregado pelo bloco `head_extra`).
- Roda no navegador; o servidor só entrega a página com os valores iniciais (o
  imposto vem de `tax_rate_pct`). Fórmulas no comentário do JS (margem, markup,
  "minha margem", desconto de fachada). A dica da barra usa o `#chart-tip` do
  painel (`data-tip`).
- Saíram da tela antiga: comparação lado a lado por marketplace, tarifa oficial
  do ML por categoria, busca de produto, simuladores e histórico das 10 últimas
  simulações (a tabela `pricing_simulations` continua no banco, sem uso). As
  contas de `app/services/pricing_calc.py` e a tabela de taxas continuam, usadas
  pelos Preços em massa.

## 35. Etapa 5a — Despesas da empresa e DRE do mês

- Tabela `expenses` (migração 0019): nome, categoria (aluguel, pessoal,
  contador, sistemas, embalagens, publicidade, energia, transporte, taxas,
  outros), valor, mensal ou única, mês inicial e final (vazio = sem fim).
- `app/services/dre.py`: por mês (no fuso da loja), soma as vendas não
  canceladas com a MESMA conta da Margem real (`order_margin`: comissão, frete e
  tarifas — no ML a partir do valor recebido —, imposto e custo do Olist) e
  subtrai as despesas que valem no mês. Mostra receita líquida, lucro das vendas
  (margem de contribuição), despesas por categoria, lucro líquido e o
  faturamento que paga as despesas (ponto de equilíbrio). Avisa vendas com taxa
  a conferir e produtos sem custo.
- Telas: `/financeiro/dre` (mês escolhido + 2 anteriores) e
  `/financeiro/despesas` (lançar, editar, encerrar pelo mês final, excluir
  lançamento por engano). Permissões: ver = "ver o financeiro"; lançar = nova
  **lancar_despesas** (Administrador, Gerente, Financeiro). Tudo no histórico
  com antes → depois (`financeiro.despesa_*`).
- Mercado Ads ainda não entra sozinho (PENDENCIAS B5): por enquanto, lançar
  publicidade como despesa.

## 36. Etapa 5b — Fornecedores e pedidos de compra

- Tabelas `suppliers`, `purchase_orders` (nº sequencial por empresa, situação
  aberto/recebido/cancelado, datas de pedido, previsão e recebimento) e
  `purchase_order_items` (SKU, nome, quantidade, custo unitário) — migração
  0020. Só no Gerente do Ano: receber um pedido **não** mexe no estoque (a
  entrada continua no Olist; a tela lembra disso).
- **Sugestão de compra** (`app/services/purchase.py`) agora considera: o que
  está "a caminho" (pedidos em aberto), o **estoque mínimo** e o **prazo** do
  produto (cadastro complementar) ou do fornecedor (pelo nome do fornecedor no
  produto). Produto sem vendas mas abaixo do mínimo também entra.
- Telas: `/compras` (filtro por situação, atrasados), `/compras/fornecedores`,
  `/compras/novo` (itens "SKU; quantidade; custo", pode vir preenchido com a
  sugestão), `/compras/{id}` (marcar recebido/cancelado, planilha para mandar
  ao fornecedor). Permissão nova **registrar_compras** (Administrador, Gerente,
  Operação); custos só para quem vê o financeiro. Histórico em `compras.*`.

## 37. Busca por palavras (todo o painel)

- `app/services/search.py`: `terms(q)` separa a busca em palavras (sem acento,
  minúsculas, sem palavras de ligação como "de"/"para") e `matches(termos,
  *textos)` exige que TODAS apareçam em algum dos textos, em qualquer ordem
  ("protetor biz" acha "Protetor Escapamento Biz"; "cg160" acha "CG 160").
- Usada em: Produtos (nome, SKU, compatibilidade, fornecedor, local), Pedidos
  (nº, nº Olist, cliente, produtos e SKUs), Preços em massa (título, MLB, SKU)
  e na busca nova da tela **Anúncios** (todos os anúncios de ML e Shopee: título,
  variação, SKU, MLB). Filtra em Python depois de ler do banco (volumes da loja
  são pequenos; acentos não dependem do banco).

## 38. Marca dos produtos

- De onde vem, nesta ordem: **escrita no painel** (`product_extras.brand`, na
  ficha do produto ou coluna `marca` da planilha) > **Olist** (`products.brand`)
  > **anúncio do Mercado Livre** (`listings.brand`, a mais comum entre os
  anúncios do produto). Migração 0021.
- Olist: a marca só vem no **detalhe** do produto (`GET /produtos/{id}`, campo
  `marca: {id, nome}`; swagger consultado em 26/11/2026 — a lista não traz).
  `sync_brands` lê até 60 detalhes por sincronização (respeita o limite de
  consultas) e só de novo quando o produto muda no Olist
  (`brand_checked_at` volta a vazio). Só leitura.
- Mercado Livre: atributo `BRAND` (Marca) da ficha do item, já lido em
  `/items?attributes=...attributes`.
- Tela Produtos: coluna **Marca** (no lugar de Fornecedor; o fornecedor
  continua na ficha e na busca), filtro **Marca** com contagem e "Sem marca",
  busca também pela marca, planilha com a coluna `marca`.

## 39. Assistente de IA (chat do painel) — Etapa 6, primeira parte

- **O que faz:** tira dúvidas sobre o painel, mostra o caminho até as telas
  (links), monta relatórios com os dados da loja (tabelas que viram planilha) e
  responde perguntas gerais. Tela `/assistente` (conversas da pessoa à esquerda)
  e botão flutuante "Assistente" em todas as páginas.
- **Só leitura, sempre:** 8 consultas em `app/ai/assistant_tools.py`
  (resumo_vendas, buscar_produtos, buscar_pedidos, estoque, dre_do_mes,
  pendencias, buscar_anuncios, compras), que reaproveitam os serviços das telas
  e respeitam as permissões de quem pergunta (sem "ver o financeiro": sem lucro,
  margem, custo nem DRE). O assistente nunca age: para responder cliente ou
  mudar preço, indica a tela de aprovação (regra "humano no controle").
- **Loop** (`app/ai/assistant.py`): Messages API com ferramentas, loop próprio
  (cada chamada passa pelo teto diário `AI_DAILY_BUDGET_BRL` e é registrada em
  `ai_usage`), no máximo 8 rodadas por pergunta, últimas 6 mensagens como
  contexto (só texto), instruções + mapa das telas permitidas com cache de
  prompt, data de hoje fora do trecho em cache. Modelo em `app/ai/models.py`
  (`assistente`: Haiku, esforço médio — trocar por Sonnet se quiser respostas
  mais elaboradas). Recusa (`refusal`) e corte (`max_tokens`) tratados.
- **Segurança:** a resposta é Markdown convertido por `app/web/markdown_lite.py`
  (escapa tudo; só links internos ou https). Conversas por pessoa e empresa
  (`assistant_conversations`/`assistant_messages`, migração 0022); ninguém abre
  a conversa de outra pessoa. Histórico registra só "pergunta feita" e as
  consultas usadas (não o texto). Permissão nova **usar_assistente** (todos os
  papéis; o administrador pode tirar). Testes com uma IA falsa, sem rede.

## 40. Onix (loja física) — leitura de custos pela API do fornecedor

- API fornecida pelo próprio fornecedor do Onix (Foxconn) em 26/11/2026:
  `GET {ONIX_API_URL}/api-produto/get-produto-por-id?id={código}` → JSON do
  produto. O endereço fica só no `.env` (nunca no código/git).
- `app/integrations/onix/client.py`: só `get_product` (GET), 3 tentativas para
  erro passageiro, pausa entre consultas. `mapping.py` lê `cod_prod`,
  `marca_prod`, `custo_prod`/`vlmedio_prod`/`custoatac_prod`
  (`ONIX_COST_FIELD`), `qtdminima_prod`, `codfab_prod`, `local_prod`.
- `app/sync/onix_sync.py`: para cada produto ativo do Olist consulta o mesmo
  código no Onix (código = SKU do Olist, confirmado pelo dono). Grava no
  cadastro complementar: custo do Onix (sempre, com histórico antes → depois),
  marca do Onix (`product_extras.onix_brand`, migração 0023; vale depois da do
  Olist) e — só se estiverem vazios — estoque mínimo, código de fábrica e local.
  Para depois de 5 produtos seguidos sem resposta (computador desligado).
- **Variações (27/11/2026):** o Olist lista o "pai" (`tipoVariacao` P, ex.:
  `capachuvadelta`) e cada variação (V, ex.: 9112, 9113). Só as variações
  existem no Onix e são vendidas: o pai não é consultado nem conta como "sem
  custo". `products.variation_kind` e `product_extras.onix_found` (migração
  0028); filtros "Sem custo (nem no Olist nem no Onix)" e "Não achado no Onix"
  em Produtos.
- **Custo do lucro (27/11/2026, regra do dono):** `app/services/costs.py`
  `unit_cost(product)` = custo do Onix (cadastro complementar) e, sem ele, o do
  Olist. Usado no lucro real, DRE, relatórios, Curva ABC, dinheiro parado, preços
  (agente e em massa) e pedidos de compra. Nada é escrito no Olist (cliente só
  leitura): o custo do Onix fica só no banco do painel.
- **Kits e SKUs que o Onix não acha (27/11/2026):** SKU no formato
  `código/quantidade` (ex.: `13914/2` = 2 caixas do 13914) não achado → consulta
  o código e grava custo × quantidade (estoque mínimo, código e local do item
  avulso não passam para o kit). Ao fim da leitura, alerta "onix:sem_custo" com
  os SKUs não achados e ainda sem custo (vai para "O que pede atenção" e para as
  automações por e-mail). Tela `/produtos/custos` ("Custos que faltam", exige
  ver_financeiro; salvar exige editar_produtos) para digitar o custo de vários de
  uma vez — fica em `product_extras.onix_cost_cents` (o Onix só sobrescreve se
  passar a achar o SKU).
  Formatos de kit aceitos: `13914/2`, `13299(2)`, `2x1626`, `1x1627/1x1626`
  (soma das peças). Custo digitado (tela, página do produto ou planilha) marca
  `product_extras.cost_manual` (migração 0029): o custo calculado do kit não passa
  por cima; só o Onix achando o SKU exato troca. Planilha: SKU comparado sem
  maiúscula/acento/espaço e aplicado a todos os produtos com o mesmo SKU.
  Worker: ao ligar e a cada `ONIX_SYNC_HOURS`; botão em Contas conectadas.
- O lucro real continua usando o custo do Olist; o do Onix aparece ao lado e o
  filtro "Custo do Onix diferente do Olist" mostra as diferenças.
- A API do Onix fica sem senha por decisão do dono (26/11/2026); a tela só
  registra isso em nota discreta. O endereço fica apenas no `.env`.

## Compatibilidade de autopeças lida do Mercado Livre (30/11/2026)

`app/sync/ml_compat.py` (passo "compatibilidade" da sincronização do ML): lê
`GET /items/{id}/compatibilities` de até 60 anúncios ativos por rodada (cada um a cada
7 dias) e, a cada 6 h, os anúncios com as tags `incomplete_compatibilities` (o ML exige
e falta: risco de pausa → alerta) e `pending_compatibilities` (sugestões do ML → aviso).
Guarda em `listing_compat` (migração 0031): total, resumo por marca (as do catálogo do
ML só vêm assim) e os veículos informados pela loja. Esses veículos viram
"marca modelo ano-ano" no cadastro complementar do produto **só quando ele está vazio**.
Aceitar sugestões ou mudar a compatibilidade no ML é escrita: fica nas ações em massa
com aprovação (ActionGateway).

## Ações em massa nos anúncios (30/11/2026)

Tela `/anuncios/massa` (permissão `aprovar_precos_anuncios`; atalho em Operação →
Anúncios). Escolhe anúncios do ML e da Shopee e cria uma **Ação proposta** por anúncio
(`app/services/bulk_listings.py`); aprovar em lote passa pelo ActionGateway, uma a uma.
Tipos novos: `situacao_anuncio` (ML `PUT /items/{id} {"status"}`; Shopee `unlist_item`) e
`compatibilidade_anuncio` (ML: aceitar sugestões `POST .../compatibilities/suggestions/accept`
ou copiar de um anúncio modelo com `item_to_copy`; Shopee: `update_item` com a lista atual +
a do modelo, ids em `listing_compat.vehicle_ids`, migração 0032). `mudar_preco` ganhou o
canal Shopee (`update_price`, só anúncio sem variações; reajuste % ou preço para uma margem
com o % real da Shopee). "Título e descrição com IA" (só ML) põe os anúncios na fila
`fila_anuncios_ia`, que o agente de Anúncios atende primeiro (5 por rodada, fora do limite
da semana). Escrita da Shopee só em `app/integrations/shopee/writes.py` (teste garante que
só o gateway importa). Anúncios da Shopee lidos por `app/sync/shopee_listings.py` (6 h).

**Atualização (30/11/2026):** variações da Shopee viram linhas próprias em `listings`
(`external_id` "item-model", SKU/preço/estoque de `get_model_list`), e o preço em massa
da Shopee vai por `model_id`. Ação "adicionar uma moto" (`compatibilidade_anuncio`,
mode "veiculo"; `app/services/vehicles.py`): Shopee acha marca/modelo/ano pelo nome em
`get_vehicle_list_by_compatibility_detail` e soma aos veículos atuais; ML descobre o
domínio de veículos pelo dump de compatibilidades e manda `products_families` (até 10
anos). Título e descrição com IA também na Shopee (`app/agents/listings_shopee.py`, fila
`fila_anuncios_ia_shopee`). Tela Reputação (`/reputacao`) com os indicadores das duas lojas.

## Layout simplificado e dinâmico (03/12/2026)

Decisão do dono: aplicar os pacotes de layout de leitura e dinâmico.

- **Leitura:** texto longo no topo das páginas vira 1 linha + `details.howto`
  ("Como é calculado?" / "Como funciona?"). Estado vazio usa `.empty-friendly`
  (uma frase, sem tabela vazia). Título da página = nome do item no menu.
- **Precificação** em 2 níveis (`partials/pricing_tabs.html`): grupos Preços
  (Correção, Sugestões de preço, Em massa, Calculadora), Concorrência
  (Concorrentes, Catálogo do ML), Promoções e Impostos e taxas. As **Sugestões de
  preço** saíram do Estoque para `/precificacao/sugestoes` (o Estoque só mostra um
  aviso com link). As rotas de aprovar/descartar continuam em `/estoque-precos/preco/...`.
- **Visão geral:** meta e ponto de equilíbrio em dois cartões lado a lado (`.goals-card`; separados a pedido do dono);
  cartões do mês sem "—"/"R$ 0,00" quando não há comparação; "Agentes agora" com
  resumo e só os agentes que pedem algo (`AgentView.pending` = ações pendentes;
  `needs_you` = pendente ou com erro).
- **Dinâmico** (`app/web/static/js/app.js`): formulários POST dentro de
  `[data-card]` são enviados por `fetch` — o cartão sai e o aviso (flash da
  resposta) aparece no canto (`showToast`); se der erro de rede, envia do jeito
  normal. Filtros `.hist-filters` aplicam ao mudar a opção. Blocos `[data-auto][id]`
  da Visão geral se atualizam a cada minuto (não mexe no bloco em uso); o quadro
  de pedidos usa HTMX `every 60s`. Tabelas longas usam `.table-wrap.is-tall`
  (cabeçalho fixo). Pedidos: botões rápidos por situação e separador por dia.
- **Barras de rolagem:** finas (8px), cor `--line`, azul ao passar o mouse (opção A do dono), no topo do `app.css`.
- **Celular:** adiado a pedido do dono (03/12/2026) — não é prioridade agora.
- **Segunda rodada (03/12/2026, itens aprovados pelo dono; ficaram de fora o número de pendências no menu e a troca do botão do robô):**
  - **Menu recolhível:** feito e desfeito a pedido do dono (04/12/2026) — os grupos ficam sempre abertos.
  - **Avisos de configuração amigáveis** (`partials/setup_notice.html`): Agentes,
    Relatórios e Automações dizem só o que falta ("A IA ainda não está ligada…"); os
    passos técnicos ficam em Contas conectadas (`#ligar-ia`, `#ligar-email`).
  - **Agentes por área** (Atendimento, Preços e anúncios, Estoque e envio, Relatórios),
    com etiqueta "Só lê" / "Pede aprovação" e uma linha "Hoje".
  - **Abas:** Anúncios (`partials/listing_tabs.html`: Qualidade, Conversão, Tendências,
    Impulsionar, Ações em massa) e Pós-venda (`partials/postsale_tabs.html`).
  - **Lucro real:** sem botões repetidos do menu; filtro "Mostrar produtos".
  - **Caixa previsto:** gráfico "Saldo dia a dia" (`balance_chart`) e tabela com os dias
    tranquilos agrupados (`table_rows`; dia com despesa ou saldo negativo aparece sempre).
  - **Perguntas e Pós-venda:** tempo relativo ("há 3 h", filtro `ago` /
    `timeutil.time_ago`) e "Respondidas hoje" mostra 5 + "Ver todas as N".
- **Terceira rodada (04/12/2026):**
  - Subtítulos de 1 linha + "Como funciona?" também em Produtos, Compras, DRE do mês,
    Publicidade, Reputação e Devoluções.
  - **Produtos:** botão "Colunas" (`details.col-picker` + `[data-col-table]`/`[data-col]`)
    escolhe quais colunas aparecem; a escolha fica no navegador (`colunas-produtos`).
    O custo só diz a origem quando não é do Olist (Onix/digitado).
  - **Publicidade** sem conta conectada e **Compras** sem pedido a caminho: estado vazio
    com uma frase e o próximo passo.
  - **Tarefas e Equipe:** blocos secundários em `details.fold-card` (abrem com um clique);
    Equipe mostra as pessoas primeiro.
- **Quarta rodada (04/12/2026):** subtítulos curtos também em Recebimentos, Gráficos,
  Curva ABC, Despesas, Automações, Datas fortes e Estoque no Full; Despesas com
  "+ Nova despesa" (`fold-card`); abas em Estoque (`partials/stock_tabs.html`) e em
  Relatórios (`?aba=email`: os POSTs de e-mail voltam para essa aba); página do produto
  em dois grupos (Compra | Anúncio, `.extra-groups`); Pedidos com o botão "Colunas".
- **Visão geral, quinta rodada (04/12/2026, aprovada pelo dono):** sai "Agentes agora" (lista
  completa em `/agentes`) e o card "Faturamento do mês" (repetia a meta). Entram: gráfico
  atual × anterior com filtro Dia / Semana / Mês (`compare_chart` em
  `app/services/overview_extras.py`; "anterior até o mesmo ponto" usa a mesma conta exata do
  card "Faturamento hoje"); anéis SVG da meta e do equilíbrio (`GoalRing`); "Mais vendidos
  da semana" (`top_products`, por SKU; a barra é a parte do total do período, como em "Por marketplace"); contagem animada dos números de hoje
  (`[data-countup]`, respeita "menos movimento"); atenção em 1 linha; quadro de pedidos no fim
  mostrando todos os pedidos com rolagem por coluna (o limite de 3 foi desfeito a pedido do dono). Recusados pelo dono: atalhos com números no
  topo, data/próxima data forte no subtítulo e "Últimas vendas".
- **Visão geral, "Este mês" (04/12/2026, opção C do dono):** divisória discreta "ESTE MÊS · DEZEMBRO"
  (`.month-head`) com "Ver lucro real →" à direita, sem margem extra (só o espaço normal entre
  os cartões). A quantidade de avisos escondidos pelo filtro fica no botão "Filtrar" (`.f-count`).

## Sugestões de layout aprovadas (04/12/2026)

- Visão geral: dica no gráfico de comparação (faixas `.hour-hit` com os textos; `app.js` mostra a
  caixinha), anéis da meta/equilíbrio na cor do ritmo (`BreakEven.on_track`: média por dia × dias
  do mês), "Mais vendidos" com link para o produto e posição contra o período anterior inteiro
  (`TopProduct.moved`, `None` = novo), "Por marketplace" com Dia / Semana / Mês
  (`month.channels_for`, `?canais=`).
- Pedidos: 4 cards (pedidos, faturamento, ticket, atrasados) contra o mesmo tanto de tempo logo antes
  (`orders.period_cards`; respeita o marketplace escolhido).
- Fotos: `listings.thumbnail` (migração 0052), lida do ML (`secure_thumbnail`/`thumbnail` de `/items`)
  e da Shopee (`image.image_url_list` de `get_item_base_info`). Só https dos servidores de imagem dos
  marketplaces (`app/core/images.py`), liberados no `img-src` da CSP. Sem foto: ícone.
- Lucro real: linha vermelha no produto com prejuízo. Estoque: barrinha de dias (vermelha < 7,
  âmbar < 15). Contas conectadas: faixa com a situação geral (Olist, ML, Shopee, Onix).
- Carregando: `htmx:beforeRequest` põe `.is-loading` no alvo; os números viram formas cinzas
  (sem animação com "menos movimento"). A atualização automática de fundo não usa isso.
