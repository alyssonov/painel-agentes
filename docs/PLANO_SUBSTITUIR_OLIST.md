# Plano: o Gerente do Ano no lugar do Olist

Escrito em 21/12/2026, a pedido do dono ("o que preciso fazer no painel pra ele
substituir o olist?"). **É um plano, não uma decisão**: nada aqui foi feito. Para
começar, o dono precisa aprovar a decisão A7 do `PENDENCIAS.md`. Ela muda as regras
fixas do `CLAUDE.md`: "o Olist é a fonte da verdade", "nunca altera estoque" e
"nunca emite nota".

## Onde estamos hoje

O que o painel **já faz sozinho**, sem depender do Olist:

- lê os pedidos direto do Mercado Livre e da Shopee;
- imprime as etiquetas;
- calcula lucro, DRE, recebimentos e o relatório do ano;
- cuida da precificação, das perguntas e do pós-venda;
- tem cadastro complementar (fornecedor, compatibilidade, custo do Onix, estoque
  mínimo), compras e despesas.

O que **ainda vem do Olist**:

| O quê | Como é hoje |
|---|---|
| Cadastro de produtos (SKU, kits, código de barras, peso, medidas, dados fiscais) | O painel copia do Olist (`products`) |
| Custo dos produtos | Copiado do Olist; mudanças guardadas em `product_cost_changes` |
| Estoque | O Olist controla e atualiza os anúncios do ML e da Shopee a cada venda |
| Nota fiscal | Emitida, cancelada e corrigida no Olist |
| Financeiro (contas a pagar e a receber, banco) | No Olist (o painel tem Despesas e Recebimentos) |

## As etapas (uma por vez, sempre com o Olist ligado até a última)

Cada etapa termina com um período de **conferência lado a lado**: o painel mostra o
que faria e compara com o Olist. Só se passa para a próxima quando os números batem.

### Etapa 1: cadastro de produtos no painel (aprovada e entregue em 21/12/2026)

> Feito: "Ficha do produto" na página de cada produto (`product_records`), importada do detalhe do
> Olist e editável; cada campo diferente do Olist aparece marcado, com o botão "Usar o do Olist";
> filtros "Ficha diferente do Olist" e "Ficha incompleta" em Produtos. Fotos e custo continuam onde
> estavam (fotos do Olist; custo no cadastro complementar). Falta: cadastrar produto que não existe
> no Olist (fica para quando o Olist for desligado).

- **O que muda:** o painel passa a ter o cadastro completo (SKU, nome, kits e
  composição, código de barras, peso, medidas, fotos, NCM, origem, custo).
- **Como entra:** importa tudo do Olist uma vez; depois se edita no painel.
- **Conferência:** um aviso para cada produto que ficar diferente do Olist.
- **O que exige do dono:** revisar os produtos com dados faltando (o painel lista).
- **Risco:** baixo. Ainda não fala com marketplace nem com a Receita.

### Etapa 2: estoque no painel

- **O que muda:** entradas (compras recebidas, devoluções), saídas (vendas do ML e
  da Shopee) e ajustes (contagem) passam a ser lançados no painel, com histórico de
  cada movimento.
- **Conferência:** por algumas semanas, o painel só calcula o estoque e compara com
  o do Olist todo dia. As diferenças viram aviso.
- **O que exige do dono:** uma contagem inicial (inventário) para começar certo.
- **Risco:** médio. Errar o estoque é vender o que não tem.

### Etapa 3: estoque nos anúncios

- **O que muda:** o painel manda a quantidade para os anúncios do ML e da Shopee
  pelas APIs oficiais, passando pelo `ActionGateway`.
- **Como liga:** primeiro com aprovação manual; depois automático, com limites (ex.:
  nunca subir mais que X unidades de uma vez; pausar o anúncio quando zera).
- **Atenção:** o Olist precisa **parar** de mandar estoque para os anúncios no mesmo
  dia, ou os dois brigam.
- **O que exige do dono:** decidir o dia da troca, de preferência num período calmo.
- **Risco:** alto. Por isso vem depois de semanas de conferência.

### Etapa 4: nota fiscal

- **O que muda:** o painel emite a NF-e de cada pedido, por um serviço autorizado.
  O painel não fala direto com a SEFAZ; quem envia a nota é um emissor contratado,
  como Focus NFe, eNotas ou PlugNotas (a escolher, consultando a documentação
  oficial na época).
- **O que entra:**
  - emissão;
  - cancelamento (até 24 h);
  - carta de correção;
  - nota de devolução;
  - envio do XML/DANFE ao marketplace;
  - nota de entrada das compras (importar o XML do fornecedor).
- **Teste:** tudo primeiro no **ambiente de homologação** (notas de teste, sem valor
  fiscal), depois algumas notas reais acompanhadas pelo contador.
- **O que exige do dono:**
  - **certificado digital A1** da empresa (arquivo e senha, guardados criptografados);
  - **contrato com o emissor** (custo por nota ou mensalidade);
  - **o contador** conferindo as regras de cada produto: NCM, CFOP, CST/CSOSN,
    ICMS, DIFAL, regime tributário e série/numeração (continuar a numeração do
    Olist);
  - informar a SEFAZ, se for preciso trocar a série.
- **Risco:** o mais alto. Nota errada é problema com a Receita, não só no painel.

### Etapa 5: financeiro completo (opcional)

- Contas a pagar e a receber, com vencimento e baixa.
- Conciliação com o extrato do banco (arquivo OFX enviado pela pessoa).
- Junta com o que já existe: Despesas, Recebimentos, Caixa previsto e DRE.
- **Risco:** baixo. Pode ficar por último, ou continuar em outro sistema.

### Etapa 6: desligar o Olist

- Exportar do Olist todo o histórico (notas, XMLs, pedidos, produtos) e guardar.
  A lei manda guardar os XMLs das notas por **5 anos**.
- Cancelar o plano só depois de um mês inteiro rodando só com o painel.

## O que muda nas regras do projeto (CLAUDE.md)

Só depois da aprovação, e uma regra por etapa:

- **Etapa 1:** "o Olist é a fonte da verdade" passa a ser "o painel é a fonte da
  verdade do cadastro".
- **Etapa 3:** "o sistema nunca altera estoque" passa a ser "estoque nos anúncios só
  pelo `ActionGateway`, com limites e auditoria".
- **Etapa 4:** "nunca emite/cancela/altera nota" passa a ser "nota fiscal só pelo
  módulo fiscal, com aprovação no início e `audit_log` de tudo".
- O modo simulação continua valendo: com `DRY_RUN=true`, nada vai para os anúncios
  nem para a SEFAZ. A nota de teste usa o ambiente de homologação.

## Tempo e custo (estimativa)

- **Etapas 1 e 2:** algumas semanas de trabalho, mais umas semanas de conferência.
- **Etapa 3:** curta para fazer, mas com conferência longa.
- **Etapa 4:** a maior, com idas e vindas com o contador; conte meses, não semanas.
- **Custos novos:** o emissor de notas e o certificado A1 (renovação anual).
  Comparar com o que se paga hoje no Olist antes de começar.

## Primeira decisão

A7 no `PENDENCIAS.md`: aprovar a **Etapa 1** (cadastro no painel, com o Olist ainda
ligado e sem mudar estoque nem nota). Ela não tem risco e já é útil sozinha.
