# Rod Auto EDI — Automação SSW 605

Automação em Python que consulta a **opção 605 do SSW** e baixa os arquivos
EDI (ZIP) de cada combinação **EDI × data**, copiando-os para as pastas
corretas na unidade de rede `P:`.

O programa evita trabalho repetido: antes de abrir o SSW, faz um
**pré-check** nas pastas de destino e consulta somente o que ainda falta.

---

## Índice

- [O que o projeto faz](#o-que-o-projeto-faz)
- [Como funciona](#como-funciona)
- [Requisitos](#requisitos)
- [Instalação](#instalação)
- [Configuração](#configuração)
- [Como usar](#como-usar)
- [Progresso no terminal](#progresso-no-terminal)
- [Pré-check: o que é consultado](#pré-check-o-que-é-consultado)
- [Estrutura do projeto](#estrutura-do-projeto)
- [Logs e recuperação](#logs-e-recuperação)
- [CAPTCHA, AWS WAF e tela branca](#captcha-aws-waf-e-tela-branca)
- [Solução de problemas](#solução-de-problemas)
- [Segurança](#segurança)

---

## O que o projeto faz

1. Faz um **pré-check** nas pastas de rede e descobre o que já foi processado.
2. Abre o SSW no navegador (Playwright), faz login e abre a tela 605.
3. Consulta, para cada EDI e cada dia, e salva os ZIPs baixados.
4. Marca as datas em que o SSW respondeu "sem dados" (para não consultar de novo).
5. Copia os ZIPs para a pasta do dia (GCE) ou do EDI (Whirlpool) de forma atômica.
6. No fim, mostra um resumo e retorna código de saída adequado para agendamento.

## Como funciona

```text
┌──────────────────┐
│  main.py         │  período, pré-check, retry, resumo
└────────┬─────────┘
         │
         ▼
┌──────────────────┐     ┌─────────────────────────────┐
│  utils.py        │────▶│  P:\ (GCE / Whirlpool)      │
│  pré-check/cópia │     │  pastas, marcadores .sem_dados │
└────────┬─────────┘     └─────────────────────────────┘
         │
         ▼
┌──────────────────┐
│  ssw_605.py      │  Playwright: login, tela 605, downloads
└──────────────────┘
```

- **GCE**: cada dia tem sua pasta. A data é considerada processada quando a
  pasta do dia tem conteúdo ou o marcador `.sem_dados`.
- **Whirlpool**: não existe pasta por dia. A data é considerada processada
  quando já existe um ZIP com aquela data ou um marcador em `.sem_dados/`.

## Requisitos

- Windows
- Python 3.11+
- Google Chrome (recomendado) ou Microsoft Edge
- Unidade `P:` mapeada e acessível
- Acesso ao SSW

## Instalação

```powershell
git clone https://github.com/jotaDev404/Rod-Auto-EDI.git
cd Rod-Auto-EDI

python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
python -m playwright install chromium
```

> Só é necessário rodar `playwright install chromium` se você usar o
> Chromium do Playwright (`NAVEGADOR_CHANNEL = None`). Com o Chrome instalado
> no Windows, o projeto usa o navegador do sistema.

## Configuração

Crie o `.env` a partir do exemplo e preencha as credenciais:

```powershell
Copy-Item .env.example .env
notepad .env
```

```text
SSW_DOMINIO=...
SSW_CPF=...
SSW_USUARIO=...
SSW_SENHA=...
```

O `.env` **não deve ser versionado nem compartilhado**.

Os demais ajustes ficam em `config.py`:

| Configuração | Para que serve |
|---|---|
| `DOWNLOADS_DIR` | pasta onde o navegador salva os ZIPs |
| `GCE_ROOT` / `WHIRLPOOL_ROOT` | raízes na unidade `P:` |
| `NAVEGADOR_CHANNEL` | `"chrome"`, `"msedge"` ou `None` |
| `EDIS_NORMAIS` / `EDIS_WHIRLPOOL` | EDIs processados |
| `ESPERA_LOGIN_SEGUNDOS` | espera pelo login (WAF pode atrasar) |
| `ESPERA_CAPTCHA_SEGUNDOS` | tempo para resolver CAPTCHA manualmente |
| `TIMEOUT_RESULTADO` | espera pelo resultado de cada consulta |
| `TIMEOUT_RESULTADO_RETRY` | espera nas repetições (ZIPs grandes demoram a começar) |
| `TENTATIVAS_POR_CONSULTA` | repetições em timeout/download cancelado |
| `ESPERA_ENTRE_TENTATIVAS` | pausa entre tentativas normais |
| `ESPERA_RECONEXAO_SEGUNDOS` | pausa maior quando a falha parece ser de Wi-Fi/internet |
| `LIMITE_FALHAS_REDE` | falhas de rede seguidas antes de parar a execução |
| `WORKERS_PRECHECK` | paralelismo do pré-check na rede |

## Como usar

Modo interativo (o programa pergunta o período):

```powershell
python main.py
```

| Tecla | Período |
|-------|---------|
| `S` | Semana passada (7 dias) |
| `Q` | Últimos 14 dias |
| `D` | Últimos 60 dias |
| `M` | Mês atual até ontem |
| `N` | Manual (`DD/MM/AAAA`) |

Modo por linha de comando:

```powershell
python main.py --modo d                      # últimos 60 dias
python main.py --modo n --de 01/08/2026 --ate 15/08/2026
python main.py --modo q --headless --auto    # agendamento
```

| Opção | Efeito |
|-------|--------|
| `--modo s\|q\|d\|m\|n` | define o período sem perguntar |
| `--de` / `--ate` | datas do modo manual (`DD/MM/AAAA`) |
| `--headless` | navegador sem interface gráfica |
| `--auto` | sem perguntas e sem pausas |
| `--sem-log` | não grava o log em `logs/` |

O código de saída é `0` quando não há pendências e `1` quando alguma
consulta ou cópia falhou — útil para o Agendador de Tarefas.

## Progresso no terminal

Durante a execução, o terminal mostra:

- uma **barra de progresso** no pré-check
  (`[PRÉ-CHECK] [#####-------] 12/20 ( 60%) | EDI ... | data`);
- uma barra no cabeçalho de cada consulta e no fim
  (`[############----] 10/15 ( 66%) CONSULTAS PROCESSADAS`);
- um **spinner** com o tempo decorrido enquanto o SSW processa a consulta.

A barra é feita de `#` e `-` (ASCII), para funcionar em qualquer console do
Windows, e é desenhada apenas na tela. O arquivo de `logs/` continua com
linhas normais, sem os caracteres de reescrita. Quando não há console
(por exemplo, no Agendador de Tarefas), a barra e o spinner ficam inativos.

## Pré-check: o que é consultado

**GCE** (todos os EDIs, exceto os da Whirlpool):

```text
P:\004 - GCE\Arquivos Json Armazem\<ano>\<mês>\<edi>\<dia>\
```

- Pasta inexistente ou vazia → consulta.
- Pasta com arquivo, subpasta com conteúdo ou `.sem_dados` → já processada.

**Whirlpool** (EDIs 2349 e 2373):

```text
P:\010 - TI\Whirlpool\Payload\<ano>\<mês>\<edi>\
```

- Existe ZIP com a data da consulta (nome `DDMMAAAAHHMMSS`) **e conteúdo
  válido** → já processada. ZIP de 0 byte ou ilegível é ignorado: a data
  volta a ser consultada e uma nova entrega pode ser copiada. Se o arquivo
  inválido tiver o mesmo nome do novo, ele é substituído.
- Existe `.sem_dados\<AAAAMMDD>` → já processada.

A data só é marcada como "sem dados" quando o SSW devolve uma mensagem
**visível** cujo texto inteiro é uma ausência confirmada (por exemplo,
`7. OK`). Mensagem oculta, trecho solto ou texto desconhecido não marca
nada: a data continua pendente e é consultada de novo. Antes de cada
consulta, mensagens visíveis da consulta anterior são fechadas; se alguma
não fechar, a consulta é adiada em vez de usar uma resposta antiga.

Se a data já estiver marcada com `.sem_dados`, mas um ZIP válido ainda
estiver em `Downloads`, o **ZIP tem prioridade**: ele é copiado e o
marcador é removido somente depois da cópia confirmada. A pasta GCE só
bloqueia a cópia quando já tem conteúdo real (arquivos ou subpastas com
conteúdo), não quando tem apenas o marcador.

## Estrutura do projeto

```text
main.py              fluxo principal, períodos e resumo final
ssw_605.py           automação do navegador (login e tela 605)
utils.py             datas, caminhos, pré-check, cópia e log
config.py            caminhos, URLs, EDIs e tempos
diagnostico_tela.py  investiga a tela branca sem fazer login
login_ssw_exemplo.py exemplo isolado do login (para compartilhar)
requirements.txt     dependências
.env.example         modelo das credenciais
```

## Logs e recuperação

Cada execução grava `logs/ssw_AAAAMMDD_HHMMSS.log` com tudo o que aparece
na tela. Se a janela for fechada, o histórico não é perdido. A barra de
progresso e o spinner não entram no log (são só visuais).

Os ZIPs baixados ficam registrados em `.ssw_execucao_downloads.jsonl`. Se o
programa for interrompido, na execução seguinte os ZIPs pendentes são
copiados para a rede e o registro antigo é arquivado como `.bak`.

A cópia usa um arquivo `.part` e só renomeia no final, então uma cópia
interrompida nunca deixa um ZIP pela metade que faria a data parecer
processada. O tamanho copiado também é conferido antes da publicação.

Se um ZIP registrado já não existe mais em `Downloads` (porque a data
já foi copiada e o arquivo foi limpo), ele aparece como **ignorado**, não
como erro: o destino na rede é conferido antes do arquivo local.

## Queda de rede / Wi-Fi

Se a conexão cair durante a execução:

- erros de conexão são repetidos com uma pausa maior
  (`ESPERA_RECONEXAO_SEGUNDOS`), dando tempo para a rede voltar;
- se a tela 605 perder os campos por causa de uma página de erro do
  navegador, ela é recarregada automaticamente;
- após `LIMITE_FALHAS_REDE` consultas seguidas sem conexão, o programa
  para de tentar e marca o restante como pendência, em vez de perder
  minutos repetindo consultas sem internet;
- os ZIPs já baixados continuam registrados no metadata e são copiados
  na execução seguinte, mesmo que a rede caia na etapa final.

Nada precisa ser refeito à mão: basta rodar o mesmo comando de novo — o
pré-check ignora o que já foi concluído e tenta só o que falta.

## CAPTCHA, AWS WAF e tela branca

O SSW usa **AWS WAF** e pode responder `HTTP 202` antes de liberar a página
de login. Enquanto o desafio roda, a tela fica branca.

A automação:

- espera até `ESPERA_LOGIN_SEGUNDOS` pelo campo de login;
- recarrega a página até `RECARGAS_LOGIN` vezes se detectar tela branca;
- registra no log se o WAF apareceu;
- se ainda não der certo, imprime um bloco `[DIAG]` com URL, título,
  `readyState`, frames e erros JavaScript antes de pedir intervenção;
- **não resolve CAPTCHA sozinha**: espera você resolver na janela e continua
  quando o menu aparece.

Se a janela abrir branca, pressione **F5**. Fechar a janela durante a espera
aborta de forma limpa.

Para investigar sem fazer login:

```powershell
python diagnostico_tela.py
python diagnostico_tela.py --perfil producao --fechar
```

## Solução de problemas

| Problema | Causa provável / solução |
|---|---|
| `Pasta GCE inacessível` | a unidade `P:` não está mapeada |
| `Credenciais do SSW não encontradas` | falta o `.env` com as 4 variáveis |
| `Não foi possível localizar a tela de login` | WAF/CAPTCHA: veja o bloco `[DIAG]` no log e pressione F5 |
| `Download.save_as: canceled` | ZIP grande cancelado pelo SSW; a consulta é repetida até `TENTATIVAS_POR_CONSULTA` vezes |
| Timeout em todas as consultas | confira no log se a tela 605 abriu; feche instâncias antigas do Chrome |
| `[AVISO] Falha ao verificar ...` | rede SMB instável: reduza `WORKERS_PRECHECK` para 1–2 |
| `[SSW 605] Mensagem não é uma ausência confirmada` | o texto não está em `MENSAGENS_SEM_DADOS`; a data continua pendente e será consultada de novo |

## Segurança

Não versionar:

- `.env` (credenciais)
- `.chrome_ssw_chrome/` (cookies da sessão do SSW)
- `logs/` e `.ssw_execucao_downloads.jsonl*` (dados operacionais)

Esses itens já estão no `.gitignore`.

---

Desenvolvido para uso interno na operação de transporte.
