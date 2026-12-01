# Gerente do Ano — painel de agentes para Mercado Livre + Shopee + Olist ERP

Painel web onde agentes de IA ajudam no dia a dia da loja: responder
perguntas, vigiar estoque, conferir notas, calcular a margem real, enviar
relatórios e mais. O **Olist ERP é a fonte da verdade**: o sistema só lê do
Olist e nunca mexe em estoque ou nota fiscal.

> **Situação atual: Fase 5.** Olist (somente leitura), Mercado Livre,
> Respondedor de perguntas, Vigia de estoque, Conferência de NF-e, Margem
> real e Relatório diário por e-mail. WhatsApp e PDFs semanal/mensal vêm a
> seguir; a Shopee já conecta (a leitura dos dados dela vem na próxima etapa).

## Requisitos

- Python 3.12 ou mais novo. No Windows, ao instalar pelo site python.org, marque
  **"Add python.exe to PATH"**.
- (Produção, Fase 8) Docker e um VPS

## Comandos

Todos os comandos são rodados no terminal, **dentro da pasta do projeto**, com
`python tarefas.py <comando>`. Funciona no Windows, Mac e Linux.

> No Windows, se `python` não for reconhecido, use `py` no lugar
> (ex.: `py tarefas.py install`). Quem tem `make` (Mac/Linux) pode usar
> `make <comando>`, que faz a mesma coisa.

## Instalação (primeira vez)

```bash
python tarefas.py install
```

Cria a pasta `.venv` e instala as dependências (demora alguns minutos).

```bash
python tarefas.py setup
```

Cria o arquivo `.env` com chaves de segurança novas. **Guarde uma cópia segura
do `.env`**, principalmente da `ENCRYPTION_KEY`: sem ela, os tokens das contas
conectadas não podem ser lidos e será preciso reconectar.

```bash
python tarefas.py migrate
```

Cria o banco de dados (arquivo `data/painel.db`).

```bash
python tarefas.py user
```

Pede e-mail, nome e senha (mínimo 10 caracteres, com letras e números). A
senha não aparece enquanto você digita, é normal.

**Esqueceu a senha?** Quem administra a equipe cria uma nova em Administração →
Equipe → Editar → Redefinir senha. Se ninguém consegue entrar (ou é a conta do
criador), rode `python tarefas.py user` no computador do painel e informe o login
(`alysson@criador`, `joao@atacadao` ou o e-mail): ele pede a senha nova, destrava a
conta e desconecta as sessões abertas.

```bash
python tarefas.py seed-demo
```

Carrega a loja fictícia (produtos, pedidos de hoje, perguntas, alertas).

## Uso (dia a dia) — jeito fácil

No Windows, dê **dois cliques em `Iniciar painel.bat`** (na pasta do projeto).
Ele faz tudo sozinho:

1. busca a versão mais nova no GitHub (se não tiver internet, segue com a atual);
2. instala dependências novas, se houver;
3. atualiza o banco de dados;
4. liga o painel e abre o navegador em http://127.0.0.1:8000.

Deixe a janela preta aberta enquanto usa o painel. Para desligar, feche a
janela (ou `Ctrl+C`).

**Atualização automática:** com o painel ligado, ele confere o GitHub a cada
minuto. Quando sai versão nova, ele baixa, faz a cópia do banco, atualiza o
banco e religa sozinho em poucos segundos (a janela preta avisa "Painel
atualizado"). Não precisa fechar nada: é só recarregar a página (F5).

Dica: clique com o botão direito em `Iniciar painel.bat` → **Mostrar mais
opções** → **Enviar para** → **Área de trabalho (criar atalho)**. Assim o
painel liga direto da área de trabalho.

No **Mac**, dê dois cliques em **`Iniciar painel.command`** (na pasta
`painel-agentes`). Ele abre o Terminal e faz o mesmo que o `.bat`. Dica: clique
com o botão direito nele → **Criar Alias** e arraste o alias para a Mesa ou
para o Dock.

Em qualquer sistema, o mesmo pode ser feito com:

```bash
python tarefas.py iniciar
```

## Colocar no ar (servidor + domínio)

Para o painel ficar ligado 24 horas, com as contas sempre conectadas e acesso
de qualquer lugar em `https://app.gerentedoano.com`: siga o guia
**[docs/IMPLANTACAO.md](docs/IMPLANTACAO.md)**. Ele cobre: comprar a VPS, instalar com
um comando (`sh deploy/instalar.sh app.gerentedoano.com`), levar os dados do
computador (`python -m app.cli copiar-banco`), cópia diária do banco e
atualização automática.

## Uso (modo desenvolvimento)

```bash
python tarefas.py dev
```

Abra http://localhost:8000 no navegador e entre com o usuário criado. Para
parar o painel, aperte `Ctrl+C` no terminal.

Em outro terminal (opcional na Fase 1):

```bash
python tarefas.py worker
```

Na Fase 1 o worker só renova os dados de simulação quando o dia vira. O próprio
painel também faz isso ao iniciar.

## O painel (menu e tema)

O menu lateral é organizado por área: **Operação** (Anúncios, Estoque e
compras, Precificação), **Atendimento** (Perguntas, Pós-venda),
**Financeiro** (Lucro real, Recebimentos, Gráficos, Curva ABC) e
**Inteligência** (Agentes, Relatórios). A Visão geral mostra o dia, o mês
comparado com o mês passado, o gráfico dos últimos 30 dias, a divisão por
marketplace, os envios de hoje e os agentes.

O painel abre no **tema escuro**. O botão de sol/lua no topo troca para o
**tema claro** (a escolha fica guardada no navegador).

## Assistente de IA

Menu **Inteligência → Assistente**, ou o botão **Assistente** no canto de
qualquer página: um chat que tira dúvidas sobre o painel, mostra onde fica cada
coisa, monta relatórios com os dados da loja (cada tabela pode ser baixada como
planilha) e responde perguntas gerais. Ele só consulta o que a pessoa já pode
ver e nunca altera nada — para agir, mostra a tela. Usa a Claude API
(`ANTHROPIC_API_KEY` no `.env`) e conta no teto diário de IA. Cada pessoa vê só
as próprias conversas.

Consultas disponíveis (todas só leitura, respeitando as permissões de quem pergunta):
vendas, produtos, pedidos, estoque, DRE, pendências, anúncios, compras, **publicidade
(Mercado Ads)**, **situação das contas conectadas** e **automações**.

## Publicidade (Mercado Ads)

Menu **Financeiro → Publicidade**: investimento em anúncios patrocinados do
Mercado Livre, vendas geradas pelos anúncios, retorno (ROAS), peso no faturamento
(TACOS), campanhas e os anúncios que mais gastaram — com o aviso "gastando sem
vender". O investimento entra **sozinho no DRE** (não lance de novo como despesa).
Só leitura: o painel não cria, pausa nem muda campanhas. Lido no máximo a cada 3
horas (o Mercado Livre fecha os números do dia às 10h). Precisa da permissão
**Publicidade** no aplicativo do DevCenter e do Product Ads ativo na conta.

## Automações (avisos por e-mail)

Menu **Inteligência → Automações**: escolha quais avisos chegam por e-mail
(algo urgente, envio atrasado, estoque acabando, venda com prejuízo, pergunta
esperando resposta, reclamações e reputação, conta com problema). Todas começam
desligadas; ligada, avisa só o que acontecer **daqui para frente**, num e-mail só
por rodada (a cada minuto), sem repetir o mesmo aviso. Tem horário silencioso
(padrão 22h às 7h: o que acontecer nesse horário chega junto quando ele acabar) e
um botão de e-mail de teste. Usa o mesmo e-mail do relatório diário (`SMTP_*`).
São avisos para a loja: nada aqui responde cliente nem muda preço ou estoque.

## Relatórios para baixar

Menu **Inteligência → Relatórios**: escolha o relatório (vendas do período, lucro
por produto ou resumo por dia, com Mercado Livre e Shopee separados) e o período,
e baixe a **planilha** (abre no Excel com acentos e números certos) ou abra a
**versão para imprimir** (Imprimir → "Salvar como PDF").

## Pedidos e lista de separação

Menu **Operação → Pedidos**: todos os pedidos com a situação do envio (a enviar,
atrasado, enviado, entregue, Full, com problema, cancelado), com busca por
número, produto, SKU ou cliente e filtros por período, marketplace e situação.
**Baixar planilha** exporta a lista. **Lista de separação de hoje** soma, por
produto, tudo que precisa sair até o fim do dia (e o que está atrasado), mostra
o estoque e tem botão para imprimir.

## Compras e fornecedores

Menu **Operação → Compras**: cadastre os fornecedores (com o prazo de entrega)
e registre os pedidos de compra — pode começar pela **sugestão de compra**, que
já vem preenchida. O que está "a caminho" é descontado da sugestão, e o painel
avisa quando um pedido passa da data prevista. Ao receber, marque como
recebido (a entrada no estoque continua sendo feita no Olist). Cada pedido tem
uma planilha para mandar ao fornecedor.

## Despesas e DRE do mês

Em **Financeiro → Despesas**, lance as despesas da empresa (aluguel, salários,
contador, sistemas, embalagens…), mensais ou únicas, com mês de início e,
se acabar, de fim. Em **Financeiro → DRE do mês** o painel mostra, mês a mês:
vendas, comissões, frete e tarifas, impostos, custo dos produtos, **lucro das
vendas**, cada despesa e o **lucro líquido** — e quanto é preciso vender para
pagar as despesas. As vendas usam a mesma conta do Lucro real.

## Preços em massa

Em **Precificação → Preços em massa** (ou pelo atalho em Estoque e compras):
escolha uma regra — preço para uma margem, reajuste em % ou ir para a
referência do Mercado Livre — e veja a prévia com o preço e o lucro de cada
anúncio antes e depois. Os que dariam prejuízo, ficariam abaixo da margem
mínima ou mudariam mais de 30% vêm desmarcados. **Criar mudanças** só cria as
propostas; elas mudam no Mercado Livre quando você marca e clica em **Aprovar
marcadas** (no modo simulação, nada é enviado).

## Produtos (cadastro complementar)

Menu **Operação → Produtos**: os produtos do Olist com a **marca** (lida do
Olist ou do anúncio do Mercado Livre; dá para escrever à mão quando não houver)
e **filtro por marca**, mais informações que ficam só no Gerente do Ano — fornecedor, custo do Onix, estoque mínimo, prazo do
fornecedor, local na prateleira e **com quais motos o produto é compatível**
(uma moto por linha, ex.: `Honda CG 160 2016-2024`). A busca encontra pela moto
também. Para atualizar muitos produtos de uma vez, baixe o modelo e use
**Enviar planilha** (serve para a planilha de custos exportada do Onix). O
Olist nunca é alterado.

## Equipe e permissões

Menu **Administração → Equipe**: adicione pessoas com uma senha provisória e
escolha o papel — **Administrador** (tudo), **Gerente** (operação e
financeiro), **Atendimento** (perguntas e mensagens), **Financeiro** (lucro,
recebimentos, relatórios) ou **Operação** (acompanhar pedidos, estoque e
anúncios). Dá para marcar permissões à mão, desativar alguém ou redefinir a
senha. O painel confere a permissão em toda tela e ação, e cada pessoa só vê no
menu o que pode abrir. Toda mudança fica no histórico.

## Onix (loja física)

O painel lê do Onix (API passada pelo fornecedor do sistema) o custo, a marca,
a quantidade mínima e o código de fábrica de cada produto, pelo mesmo código do
Olist — só leitura. Configure `ONIX_API_URL` no `.env` (só o endereço base) e,
se quiser, `ONIX_COST_FIELD` (`custo_prod`, `vlmedio_prod` ou
`custoatac_prod`). A leitura roda ao ligar e a cada `ONIX_SYNC_HOURS`, ou pelo
botão em **Contas conectadas → Onix**. Estoque mínimo, código e local só são
preenchidos quando estão vazios no painel.

**O custo do Onix é o usado no lucro** (vendas, DRE, relatórios, preços). Produto
sem custo no Onix usa o custo do Olist. O Olist nunca é alterado. Produto com
variações: o "pai" (ex.: `capachuvadelta`) não é consultado; cada variação (9112,
9113…) é. Em **Produtos**, os filtros "Sem custo" e "Não achado no Onix" mostram o
que falta.

## Conectar o Olist ERP (somente leitura)

1. No Olist: **Menu > Configurações > aba Geral > Aplicativos > + novo
   aplicativo**. Na URL de redirecionamento, coloque
   `http://localhost:8000/integracoes/olist/retorno`. Nas permissões, marque
   só o necessário (pedidos, produtos, estoque, notas fiscais). Salve e copie
   o Client ID e o Client Secret.
2. No arquivo `.env` (abra com `notepad .env` no terminal, na pasta do
   projeto), preencha `OLIST_CLIENT_ID` e `OLIST_CLIENT_SECRET`. **Nunca**
   envie essas chaves por chat ou e-mail.
3. Ligue o painel e clique em **Contas conectadas** (canto inferior esquerdo)
   → **Conectar o Olist**. Entre com o login do Olist e autorize.
4. A importação começa sozinha (pedidos dos últimos 15 dias, produtos,
   estoque e notas). Depois, o painel busca novidades a cada 2 minutos
   enquanto estiver ligado.

Bom saber:
- A autorização do Olist vale **1 dia sem uso**. Se o painel ficar desligado
  por mais tempo, aparece um alerta: é só clicar em **Conectar de novo**.
- Ao conectar, a loja fictícia da simulação é apagada.
- Em **Contas conectadas** também fica a **alíquota de impostos** usada na
  margem real (informada pela contabilidade).

## Conectar o Mercado Livre

1. Em developers.mercadolivre.com.br/devcenter (com a conta **da loja**), o
   aplicativo deve ter:
   - URI de redirect: `https://alyssonov.github.io/painel-retorno/mercadolivre/`
     (o Mercado Livre exige HTTPS público; essa página, no repositório
     `alyssonov/painel-retorno`, só repassa o login para o painel local);
   - fluxos **Authorization Code** e **Refresh Token**, com **PKCE**;
   - permissões: Usuários (leitura), Comunicações pré e pós-venda (leitura e
     escrita), Publicação (leitura), Métricas (leitura), Venda e envios
     (leitura); o resto sem acesso. Sem tópicos de notificação.
2. No `.env`, preencha `ML_CLIENT_ID` e `ML_CLIENT_SECRET`.
3. Em **Contas conectadas**, clique em **Conectar o Mercado Livre** e autorize.

O painel passa a ler, a cada minuto: perguntas, reputação e a taxa de cada
venda (que entra na margem real). Nesta etapa **nada é respondido**.

## Conectar a Shopee

Usa a **Shopee Open Platform** (API v2 oficial), **só leitura**. A cada 10
minutos (`SHOPEE_SYNC_MINUTES`) o painel lê os pedidos alterados: a situação e o
**prazo de despacho** de cada um (entra no quadro "Envios de hoje", na central de
pedidos e na lista de separação) e a **taxa e o valor que a loja recebe** por venda
(entram no lucro real). Os pedidos em si continuam vindo do Olist; a Shopee
completa com prazo e taxas, ligando pelo número do pedido. Nenhum dado pessoal
do comprador é pedido (nome, endereço, telefone).

1. Com o cadastro aprovado, em **open.shopee.com → Console → App List**, abra o
   app (tipo "Seller In House System").
2. No app, em **Live Redirect URL Domain**, coloque `https://alyssonov.github.io`
   e peça a liberação (**Go Live**); as chaves de produção só saem depois dela.
3. No `.env` do painel, preencha `SHOPEE_PARTNER_ID` e `SHOPEE_PARTNER_KEY`
   (o par **Live**, de produção). Feche a janela do painel e ligue de novo.
4. Em **Contas conectadas**, clique em **Conectar a Shopee**, entre com a conta
   principal da loja, digite o código do celular e confirme. Escolha **365
   dias** de validade.

O acesso dura 4 horas e o painel renova sozinho (a renovação vale 30 dias, e a
autorização, até 365). Passou disso, é só clicar em **Conectar de novo**.

## Respondedor de perguntas (Agente 1)

1. Crie uma chave em console.anthropic.com (organização da empresa, cartão em
   Billing e **limite mensal de gasto**) e coloque no `.env`:
   `ANTHROPIC_API_KEY=...`.
2. Em **Agentes**, clique em **Ativar** no Respondedor de perguntas e ajuste
   as **Regras das respostas** (nome da loja, tom, prazo de envio, garantia).
3. A cada 3 minutos ele lê as perguntas novas e sugere uma resposta usando a
   ficha do anúncio, o estoque do Olist e as regras da loja.
4. Em **Perguntas**, você **Aprova**, **Edita** ou **Responde você mesmo**.
   Pedidos de desconto/negociação, confiança baixa ou assuntos fora da ficha
   ficam marcados como **Precisa de você**.
5. Modo **Automático** (opcional, em Agentes): só respostas com confiança
   **alta** saem sozinhas; o resto continua esperando você.

Custo: usa o modelo mais barato (Claude Haiku), com cache de perguntas
repetidas e teto diário (`AI_DAILY_BUDGET_BRL`). O gasto estimado do dia
aparece na Visão geral e em Agentes. Com `DRY_RUN=true`, as respostas
aprovadas **não são enviadas** (ficam marcadas como simulação).

## Vigia de estoque, Conferência de NF-e e Margem real (Fase 4)

Agentes **sem IA** (custo zero), que só **leem e avisam** — nunca alteram
estoque, pedidos ou notas. Ative cada um em **Agentes**; as regras (dias de
alerta, horas sem nota, margem mínima...) ficam em "Regras deste agente".

- **Vigia de estoque** (a cada 30 min): média de vendas por dia, previsão de
  quando cada produto acaba, produtos esgotados e divergência entre o estoque
  do Olist e o dos anúncios do Mercado Livre (anúncios Full ficam de fora).
  Página: **Estoque e preços**.
- **Conferência de NF-e** (a cada 30 min): pedido "Pronto para envio" sem
  nota (urgente), pedido parado sem nota há mais de X horas e notas
  rejeitadas/denegadas. A correção é sempre feita no Olist.
- **Margem real** (a cada hora): lucro por produto e por venda (preço − taxa
  do marketplace − frete − custo do produto − impostos), avisos de prejuízo,
  margem abaixo da mínima e produtos sem custo no Olist. Página: **Margem
  real** (hoje, 7 ou 30 dias).

- **Alerta de despacho** (a cada 15 min): pedidos do Mercado Livre que
  precisam ser despachados dentro do prazo de aviso (padrão 24 h) e os que já
  passaram do prazo (urgente). O prazo vem do próprio Mercado Livre. Envios
  Full ficam de fora.
- **Termômetro da reputação** (a cada hora): taxas de reclamações, atrasos e
  cancelamentos do Mercado Livre comparadas com o limite do "verde" (ajustável
  em Agentes; padrões 2%, 10% e 1,5%). Avisa ao chegar a 80% do limite e
  alerta quando passa dele.

Os alertas aparecem em "O que pede atenção" e **somem sozinhos** quando o
problema é resolvido.

## Relatório diário por e-mail (Fase 5)

1. No Gmail que vai **enviar** os relatórios: myaccount.google.com >
   Segurança > ative a **Verificação em duas etapas** > **Senhas de app** >
   crie "Painel de Agentes" e copie a senha de 16 letras.
2. No `.env`: `SMTP_USER=seu@gmail.com` e `SMTP_PASSWORD=<senha de app>`.
   Feche e abra o painel.
3. Em **Relatórios**, cadastre quem recebe (e-mails separados por vírgula) e
   clique em **Enviar agora (teste)**.
4. Em **Agentes**, ative o **Relatório diário**. O horário (padrão 19h) fica
   em "Regras deste agente".

O resumo traz vendas, faturamento (comparado com ontem), margem real, mais
vendidos, perguntas, o que pede atenção e o que cada agente fez. Se o
computador estiver desligado no horário, sai assim que o painel ligar (até o
fim do dia), e nunca duas vezes. Falha no envio vira alerta. Sem custo de IA.

## Precificação (calculadora "Saia do Prejuízo")

No menu **Precificação**, a calculadora criada pelo dono, nas cores do painel:

- **Descobrir preço de venda:** informe custo, tarifa do marketplace (%), taxa
  fixa (R$), publicidade (%), imposto (%) e outros custos (R$), e escolha
  **margem** (lucro em % do preço) ou **markup** (lucro em % do custo, sobre o
  valor que sobra). Mostra o preço, a margem/markup, o valor a receber e o
  lucro líquido. **Desconto no anúncio** calcula o preço "de" para o comprador
  pagar exatamente o preço calculado.
- **Descobrir minha margem:** informe o preço que você cobra hoje e veja margem,
  markup e lucro (fica vermelho quando dá prejuízo).
- **Detalhamento:** barra com a parte de cada custo no preço (passe o mouse) e a
  conta linha a linha.

O imposto já começa com a alíquota da loja (Contas conectadas). Só faz contas:
nada é salvo nem muda nos anúncios. Para mudar preços de verdade, use **Preços
em massa** (com aprovação). As taxas da Shopee/TikTok de referência ficam em
**Precificação → Tabela de taxas**.

## Anúncios (Fase 7 — agente Criador e otimizador de anúncios)

No menu **Anúncios**: a nota de qualidade de cada anúncio no Mercado Livre
(Básica, Satisfatória, Profissional) e o que o Mercado Livre pede para
melhorar, com o link oficial para corrigir. O agente escolhe os anúncios
fracos que mais vendem e sugere uma descrição nova (e um título novo, só para
anúncios sem vendas — regra do Mercado Livre), usando apenas a ficha técnica.
Você lê, edita e clica em **Aprovar e publicar** — o agente nunca publica
sozinho, nem no modo automático. Limites (nota mínima e sugestões por semana)
em **Agentes**.

## Preços (Fase 7 — agente Monitor de preços)

O agente compara cada anúncio com as **referências de preço oficiais do Mercado
Livre** e calcula o lucro no preço novo com o custo do produto. Ele só sugere
baixar se o lucro continuar acima da **margem mínima** (padrão 15%, em
**Agentes → Monitor de preços**) e sugere subir quando você está abaixo da
concorrência. As sugestões aparecem em **Estoque e preços → Sugestões de
preço**: aprove (pode editar o valor) ou descarte. Anúncios em promoção, com
variações ou com a automatização de preços do Mercado Livre ficam de fora.
Nada muda no modo simulação.

## Sugestão de compra

Em **Estoque e preços**, o quadro **Sugestão de compra** mostra o que repor,
quantas unidades e o custo estimado (custo do produto), com o botão **Baixar
planilha** para mandar ao fornecedor. Em **Agentes → Vigia de estoque** você
ajusta quantos dias o fornecedor leva para entregar e para quantos dias de
vendas quer comprar.

## Produtos parados

Também em **Estoque e preços**: produtos com estoque que não vendem há mais de
60 dias, ou com estoque para mais de 180 dias, e quanto dinheiro está
empatado neles (estoque × custo do produto). Para isso o painel importa, aos
poucos e em segundo plano, até 120 dias de vendas antigas do Olist
(`OLIST_HISTORY_DAYS`). Os dois limites se ajustam em **Agentes → Vigia de
estoque**.

## Conferir uma venda

Em **Margem real**, digite o número da venda (do Mercado Livre, do pacote ou do
pedido no Olist) em **Conferir uma venda**. O painel mostra a conta linha por
linha: preço, comissão, frete e tarifas, **quanto você recebe** (Mercado Pago),
custo do produto, impostos e lucro — para comparar com o "detalhe da venda" do
Mercado Livre. Sem número, a página lista as vendas recentes.

## Gráficos

Em **Margem real → Gráficos**: faturamento e lucro real dia a dia (30 ou 90
dias), com o melhor dia, os dias no prejuízo (em vermelho) e os números em
tabela. Passe o mouse em cada barra para ver o valor do dia.

## Previsão de recebimentos

Em **Margem real → Previsão de recebimentos**: quanto dinheiro das vendas do
Mercado Livre fica disponível no Mercado Pago em cada dia dos próximos 30 dias
(valor líquido, já sem taxas e frete), o total a liberar e o que foi liberado
na última semana. As datas vêm do Mercado Pago e podem mudar (entrega atrasada,
reclamação); o painel confere de novo a cada poucas horas. Usa o mesmo acesso
do Mercado Livre conectado: não precisa conectar nada novo.

## Curva ABC

Em **Margem real → Curva ABC dos produtos**: os produtos do que mais vende
para o que menos vende, separados em **A** (os poucos que fazem 80% do
faturamento), **B** (os próximos 15%) e **C** (o resto). Dá para ver por
faturamento ou por lucro real, em 30, 90 ou 120 dias, e baixar a planilha.

## Avaliações e devoluções (Fase 7)

Em **Pós-venda → Avaliações e devoluções por produto**: para cada produto,
nota das avaliações, avaliações negativas (com o texto), reclamações e
devoluções por motivo e a taxa de problema (reclamações ÷ vendidos), nos
últimos 90 dias. Quando um produto acumula queixas, a IA resume uma vez por
semana o que se repete e sugere o que corrigir. Ative o agente **Avaliações e
devoluções** em **Agentes**. Ele só lê e avisa.

## Pós-venda (Fase 6)

Com o Mercado Livre conectado, o painel lê as **mensagens dos compradores** e
as **reclamações abertas** (sem marcar nada como lido no Mercado Livre).

1. Em **Agentes**, ative o **Pós-venda** (padrão: manual).
2. Em **Pós-venda** aparecem:
   - **Reclamações abertas**: o problema, se é a sua vez de agir, até quando e
     se afeta a reputação. Elas são resolvidas no próprio Mercado Livre.
   - **Mensagens aguardando você**: a conversa, o pedido, a situação do envio
     e a resposta sugerida. **Aprovar**, **Editar**, **Responder eu mesmo** ou
     **Tirar da fila**. Limite de 350 caracteres (regra do Mercado Livre).
3. Troca, devolução, defeito, cancelamento e pedidos com reclamação sempre vão
   para você, sem sugestão automática.

No modo simulação nada é enviado ao comprador.

## Modo simulação (`DRY_RUN`)

- Ligado por padrão (`DRY_RUN=true` no `.env`).
- O painel mostra a etiqueta **Modo simulação** no topo, ao lado do seu nome.
- **Nenhuma** ação real é enviada a clientes ou lojas.
- Sem conta conectada, mostra uma loja fictícia. Com o Olist conectado,
  mostra os dados reais (só leitura) e a faixa avisa isso.
- Os dados fictícios ficam marcados (`is_demo`) e a simulação se recusa a
  rodar se o `DRY_RUN` estiver desligado ou se houver uma conta real
  conectada.
- Só desligue quando o dono da loja decidir, editando o `.env`.

## Configuração (`.env`)

Todas as opções estão comentadas em `.env.example`. As principais:

| Variável | Para que serve |
|---|---|
| `DRY_RUN` | Modo simulação (padrão `true`) |
| `SECRET_KEY` | Assina o cookie de login |
| `ENCRYPTION_KEY` | Criptografa os tokens das contas conectadas |
| `SESSION_COOKIE_SECURE` | `true` em produção (HTTPS) |
| `DATABASE_URL` | SQLite no desenvolvimento, PostgreSQL em produção |
| `LOGIN_MAX_ATTEMPTS` / `LOGIN_LOCK_MINUTES` | Bloqueio após senhas erradas |
| `AI_DAILY_BUDGET_BRL` | Teto de gasto diário com IA |

O `.env` **nunca** vai para o git (está no `.gitignore`).

## Testes

```bash
python tarefas.py test
```

Os testes usam bancos temporários e nunca acessam a internet.

## Segurança (o que já existe)

- Senhas com hash Argon2, bloqueio temporário após 5 tentativas erradas,
  mensagem de erro que não revela se o e-mail existe.
- Sessão em cookie assinado, `HttpOnly`, `SameSite=Lax` (e `Secure` em
  produção), expira em 12 horas; trocar a senha derruba as sessões antigas.
- Proteção CSRF em todos os formulários.
- Cabeçalhos de segurança (CSP restrita, sem iframes, sem cache de páginas com
  dados).
- Tokens OAuth guardados criptografados (usado a partir da Fase 2).
- Registro de auditoria só de inserção: logins, criação de usuário, carga da
  simulação. Tentativas de alterar ou apagar são bloqueadas.

## Estrutura

```
app/
  config.py         configurações (.env)
  main.py           painel web (FastAPI)
  worker.py         agendador dos agentes
  cli.py            comandos de administração
  core/             banco, segurança, auditoria, datas, dinheiro
  models/           tabelas do banco
  services/         regras de negócio (visão geral, margem, regras da loja)
  agents/           agentes (registro; lógica a partir da Fase 3)
  fake_data/        dados de simulação
  web/              rotas, templates, CSS, htmx
alembic/            migrações do banco
tests/              testes automáticos
docs/               arquitetura e (na Fase 8) guia de implantação
tarefas.py          atalhos dos comandos (substitui o make)
```
