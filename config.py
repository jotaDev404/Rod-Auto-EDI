"""Configurações gerais da automação SSW.

Este é o único lugar onde ficam caminhos, URLs, EDIs e tempos.
Qualquer ajuste de ambiente deve ser feito aqui.
"""

from pathlib import Path

# =========================================================
# CAMINHOS LOCAIS
# =========================================================

# Pasta onde o navegador salva os ZIPs baixados do SSW.
# Path.home() funciona para qualquer usuário do Windows (e evita um
# caminho fixo com o nome de uma pessoa no código publicado).
DOWNLOADS_DIR = Path.home() / "Downloads"

# Pasta do projeto (funciona mesmo se o script for chamado de outro diretório).
BASE_DIR = Path(__file__).resolve().parent

# Registro dos downloads da execução atual (uma linha JSON por ZIP).
METADATA_FILE = BASE_DIR / ".ssw_execucao_downloads.jsonl"

# Perfil persistente do Chrome (guarda a sessão do SSW).
PERFIL_NAVEGADOR = BASE_DIR / ".chrome_ssw"

# Navegador usado pelo Playwright:
#   None      -> Chromium bundled do Playwright (modo antigo, dava tela branca)
#   "chrome"  -> Google Chrome instalado no Windows
#   "msedge"  -> Microsoft Edge instalado no Windows
NAVEGADOR_CHANNEL = "chrome"

# Argumentos extras na inicialização. "--disable-gpu" costuma resolver
# janela 100% branca em máquinas Windows com driver de vídeo problemático.
NAVEGADOR_ARGS = ("--disable-gpu",)

# Logs de execução.
LOG_DIR = BASE_DIR / "logs"

# =========================================================
# PASTAS DE REDE (SERVIDOR P:)
# =========================================================

GCE_ROOT = Path(r"P:\004 - GCE\Arquivos Json Armazem")
WHIRLPOOL_ROOT = Path(r"P:\010 - TI\Whirlpool\Payload")

# =========================================================
# SSW
# =========================================================

SSW_URL_LOGIN = "https://tms.ssw.inf.br/bin/ssw0422"
SSW_URL_605 = "https://tms.ssw.inf.br/bin/ssw2461"

# =========================================================
# EDIS
# =========================================================

EDIS_NORMAIS = [
    "1771",
    "1772",
    "1773",
    "1774",
    "1775",
    "1776",
    "1777",
    "1778",
    "1779",
    "1780",
    "1988",
    "3409",
    "3441",
]

EDIS_WHIRLPOOL = [
    "2349",
    "2373",
]

# Lista usada pelo pré-check. Derivada das duas acima para não divergir.
EDIS = EDIS_NORMAIS + EDIS_WHIRLPOOL

# =========================================================
# EXECUÇÃO
# =========================================================

HEADLESS = False

# Segundos de espera pelo resultado de cada consulta.
TIMEOUT_RESULTADO = 60

# Nas retentativas, espera mais: o SSW pode ainda estar preparando um
# ZIP grande que foi cancelado/estourou o tempo na primeira tentativa.
TIMEOUT_RESULTADO_RETRY = 180

# Quantas vezes uma consulta é repetida quando dá timeout ou quando o
# download é cancelado (ZIPs grandes do EDI 1772 podem passar de 150 MB).
TENTATIVAS_POR_CONSULTA = 3

# Quantas verificações de pré-check em paralelo na unidade P:.
WORKERS_PRECHECK = 8

# Pausa entre tentativas normais (timeout do SSW, download cancelado).
ESPERA_ENTRE_TENTATIVAS = 5

# Pausa maior quando a falha parece ser de conexão (Wi-Fi/internet).
# Dá tempo para a rede voltar antes de repetir a consulta.
ESPERA_RECONEXAO_SEGUNDOS = 30

# Depois de quantas consultas seguidas com falha de rede o programa
# para de tentar e deixa o restante como pendência (evita perder
# minutos repetindo consultas sem internet).
LIMITE_FALHAS_REDE = 2

# =========================================================
# LOGIN / TELA BRANCA
# =========================================================

# O SSW pode responder HTTP 202 com um desafio do AWS WAF antes de
# liberar a tela de login. Enquanto o JavaScript do WAF roda, a página
# fica branca. Por isso a espera pelo campo de login é maior que 15s.
ESPERA_LOGIN_SEGUNDOS = 60

# Se ainda assim a página estiver branca, recarrega automaticamente
# antes de pedir intervenção manual.
RECARGAS_LOGIN = 2

# Trechos de URL que identificam o desafio anti-bot do WAF.
WAF_URLS = ("awswaf.com", "challenge.js", "mp_verify")

# =========================================================
# CAPTCHA / INTERVENÇÃO MANUAL
# =========================================================

# Segundos que a automação espera você resolver o CAPTCHA na janela aberta.
ESPERA_CAPTCHA_SEGUNDOS = 900

# De quanto em quanto tempo o aviso aparece de novo no console.
INTERVALO_AVISO_CAPTCHA = 30

# Pistas usadas APENAS para avisar que parece haver CAPTCHA na tela.
# O fim da espera é detectado pela página esperada aparecer (menu/605),
# então funciona mesmo que o CAPTCHA seja um componente proprietário.
CAPTCHA_SELETORES = (
    'iframe[src*="captcha" i]',
    '[class*="captcha" i]',
    '[id*="captcha" i]',
    ".g-recaptcha",
    ".h-captcha",
)

CAPTCHA_TEXTOS = (
    "CAPTCHA",
    "SOU HUMANO",
    "NAO SO UM ROBO",
    "VERIFIQUE SE VOCE",
)

# =========================================================
# MENSAGENS DO SSW 605
# =========================================================

# Textos (sem acento, maiúsculos) que indicam "não há dados".
# A comparação é feita com a mensagem INTEIRA, não por trecho: assim
# "EDI NAO ENCONTRADO" não vira "sem dados" e não faz a data ser pulada.
# Só entram aqui mensagens de ausência confirmadas.
MENSAGENS_SEM_DADOS = (
    "SEM DADOS",
    "NAO EXISTEM DADOS",
    "NAO HA DADOS",
    "NENHUM DADO",
    "NENHUM ARQUIVO",
    # O SSW 605 responde exatamente isso quando não há dados para a
    # combinação EDI/data (confirmado nos logs de 23/11 e 09/12/2026).
    "7. OK",
)

# Se a mensagem contiver alguma destas palavras, ela é tratada como
# ERRO (e a data NÃO é marcada como "sem dados"). Isso evita perder
# uma data por causa de uma mensagem de sessão expirada, por exemplo.
PALAVRAS_ERRO = (
    "ERRO",
    "FALHA",
    "SENHA",
    "EXPIRAD",
    "INVALID",
    "ACESSO NEGADO",
    "NAO AUTENTICADO",
    "SESSAO",
)
