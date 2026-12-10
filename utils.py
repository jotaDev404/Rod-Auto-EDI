"""Funções de apoio: datas, caminhos da rede, pré-check e cópia dos ZIPs."""

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta
import json
import os
import random
from pathlib import Path
import re
import shutil
import sys
import time
from threading import Lock
from zipfile import BadZipFile, ZipFile
from zlib import error as ErroDescompressao

import config

# =========================================================
# CONFIGURAÇÕES (reexportadas de config.py)
# =========================================================

EDIS = config.EDIS
EDIS_NORMAIS = config.EDIS_NORMAIS
EDIS_WHIRLPOOL = config.EDIS_WHIRLPOOL

GCE_ROOT = config.GCE_ROOT
WHIRLPOOL_ROOT = config.WHIRLPOOL_ROOT

# Arquivo colocado dentro da pasta do dia quando o SSW respondeu
# que não há dados. Assim a pasta deixa de estar "vazia" e a data
# não é consultada de novo.
MARCADOR_SEM_DADOS = ".sem_dados"

# Itens que NÃO contam como "conteúdo" de uma pasta do dia:
# lixo do Windows e cópias incompletas.
NOMES_IGNORADOS = {
    "desktop.ini",
    "thumbs.db",
    ".ds_store",
}

SUFIXOS_IGNORADOS = (
    ".part",
    ".tmp",
)

MESES = {
    1: "Janeiro",
    2: "Fevereiro",
    3: "Março",
    4: "Abril",
    5: "Maio",
    6: "Junho",
    7: "Julho",
    8: "Agosto",
    9: "Setembro",
    10: "Outubro",
    11: "Novembro",
    12: "Dezembro",
}


# =========================================================
# DATAS
# =========================================================

def gerar_datas(data_inicial: date, data_final: date):
    """Gera todas as datas entre inicial e final, incluindo as duas."""

    atual = data_inicial

    while atual <= data_final:
        yield atual
        atual += timedelta(days=1)


def semana_passada():
    """Retorna os 7 dias anteriores a hoje.

    Exemplo: hoje = 31/08 -> retorna 24/08 até 30/08.
    """

    hoje = date.today()

    return [
        hoje - timedelta(days=i)
        for i in range(7, 0, -1)
    ]


def parse_data(texto: str) -> date:
    """Aceita DD/MM/AAAA."""

    try:
        return datetime.strptime(
            texto.strip(),
            "%d/%m/%Y",
        ).date()

    except ValueError:
        raise ValueError(
            "Data inválida. Use o formato DD/MM/AAAA."
        )


def formatar_duracao(segundos: float) -> str:
    """Transforma segundos em um texto curto (ex.: 1h 02m 03s)."""

    segundos = int(max(0, segundos))
    horas, resto = divmod(segundos, 3600)
    minutos, segundos = divmod(resto, 60)

    if horas:
        return f"{horas}h {minutos:02d}m {segundos:02d}s"

    if minutos:
        return f"{minutos}m {segundos:02d}s"

    return f"{segundos}s"


# =========================================================
# PROGRESSO NO TERMINAL
# =========================================================

def barra_texto(feitos, total, largura=28) -> str:
    """Barra ASCII (funciona em qualquer console do Windows)."""

    total = max(1, int(total))
    feitos = max(0, min(int(feitos), total))
    pct = feitos * 100 // total
    preenchido = feitos * largura // total

    return (
        f"[{'#' * preenchido}{'-' * (largura - preenchido)}] "
        f"{feitos}/{total} ({pct:3d}%)"
    )


class BarraProgresso:
    """Barra ao vivo no console; nunca escreve no arquivo de log.

    Sem console (Agendador de Tarefas), fica inativa.
    """

    def __init__(self, total, prefixo="", largura=28):
        self.total = max(0, int(total))
        self.prefixo = prefixo
        self.largura = max(10, int(largura))
        self.feitos = 0
        self.console = sys.__stdout__
        self.ativo = self.console is not None and self.total > 0
        self._tamanho = 0

    def atualizar(self, feitos=None, sufixo=""):
        if feitos is not None:
            self.feitos = max(0, min(int(feitos), self.total))

        if not self.ativo:
            return

        linha = (
            self.prefixo
            + barra_texto(self.feitos, self.total, self.largura)
            + sufixo
        )

        # Espaços no fim apagam o que sobrou da linha anterior.
        linha = linha.ljust(self._tamanho)
        self._tamanho = max(self._tamanho, len(linha))

        print("\r" + linha, end="", flush=True, file=self.console)

    def limpar(self):
        if not self.ativo or not self._tamanho:
            return

        print(
            "\r" + " " * self._tamanho + "\r",
            end="",
            flush=True,
            file=self.console,
        )
        self._tamanho = 0

    def finalizar(self):
        if not self.ativo:
            return

        if self._tamanho:
            print(file=self.console)

        self.ativo = False
        self._tamanho = 0


class Spinner:
    """Indicador de atividade com tempo decorrido, só no console."""

    QUADROS = ("|", "/", "-", "\\")

    def __init__(self, prefixo=""):
        self.prefixo = prefixo
        self.console = sys.__stdout__
        self.ativo = self.console is not None
        self.inicio = time.time()
        self.indice = 0
        self._tamanho = 0

    def atualizar(self):
        if not self.ativo:
            return

        quadro = self.QUADROS[self.indice % len(self.QUADROS)]
        self.indice += 1
        decorrido = formatar_duracao(time.time() - self.inicio)
        linha = f"{self.prefixo}{quadro} {decorrido}"
        linha = linha.ljust(self._tamanho)
        self._tamanho = max(self._tamanho, len(linha))

        print("\r" + linha, end="", flush=True, file=self.console)

    def limpar(self):
        if not self.ativo or not self._tamanho:
            return

        print(
            "\r" + " " * self._tamanho + "\r",
            end="",
            flush=True,
            file=self.console,
        )
        self._tamanho = 0

    def finalizar(self):
        if not self.ativo:
            return

        if self._tamanho:
            print(file=self.console)

        self.ativo = False
        self._tamanho = 0


# =========================================================
# NOMES DE MÊS
# =========================================================

def nome_mes_gce(mes: int) -> str:
    """GCE: 001 - Janeiro, 002 - Fevereiro, ..."""

    return f"{mes:03d} - {MESES[mes]}"


def nome_mes_whirlpool(mes: int) -> str:
    """Whirlpool: 01 - Janeiro, 02 - Fevereiro, ..."""

    return f"{mes:02d} - {MESES[mes]}"


# =========================================================
# CAMINHOS
# =========================================================

def caminho_gce(edi: str, data: date) -> Path:
    return (
        GCE_ROOT
        / str(data.year)
        / nome_mes_gce(data.month)
        / str(edi)
        / str(data.day)
    )


def caminho_gce_pai(edi: str, data: date) -> Path:
    return (
        GCE_ROOT
        / str(data.year)
        / nome_mes_gce(data.month)
        / str(edi)
    )


def caminho_whirlpool(edi: str, data: date) -> Path:
    return (
        WHIRLPOOL_ROOT
        / str(data.year)
        / nome_mes_whirlpool(data.month)
        / str(edi)
    )


def caminho_marcador_whirlpool(edi: str, data: date) -> Path:
    """Whirlpool não tem pasta por dia: o marcador fica dentro da
    pasta do EDI, um arquivo por data."""

    return (
        caminho_whirlpool(edi, data)
        / MARCADOR_SEM_DADOS
        / data.strftime("%Y%m%d")
    )


# =========================================================
# EXTRAIR DATA DO ZIP
# =========================================================

def extrair_data_do_zip(nome_arquivo: str):
    """Extrai a data do ZIP procurando DDMMAAAA + HHMMSS.

    Exemplo: rod_ssw2911_2349_25082026143015.zip -> date(2026, 8, 25).

    Retorna None quando o nome não segue o padrão.
    """

    nome = Path(nome_arquivo).name

    padrao = re.search(
        r"(?<!\d)(\d{2})(\d{2})(\d{4})(\d{6})(?!\d)",
        nome,
    )

    if not padrao:
        return None

    dia, mes, ano, _hora = padrao.groups()

    try:
        return date(int(ano), int(mes), int(dia))

    except ValueError:
        return None


def extrair_edi_do_zip(nome_arquivo: str, edis_conhecidos=None):
    """Descobre o EDI pelo nome do ZIP.

    Exemplo: rod_ssw2911_2349_25082026143015.zip -> "2349".

    Só considera os EDIs informados (para não confundir outros números
    do nome, como o código 2911 do relatório). Retorna None se nenhum
    EDI conhecido aparecer no nome.
    """

    nome = Path(nome_arquivo).name

    if edis_conhecidos is None:
        edis_conhecidos = EDIS

    for edi in edis_conhecidos:
        edi = str(edi)

        if f"_{edi}_" in nome or f"_{edi}." in nome:
            return edi

    return None


# =========================================================
# PRE-CHECK GCE
# =========================================================

def pasta_tem_conteudo(pasta: Path, incluir_marcador=True) -> bool:
    """True se a pasta existe e tem pelo menos um item válido.

    Contam: arquivos com conteúdo, subpastas com algo dentro e, por
    padrão, o marcador .sem_dados.

    Não contam: desktop.ini, Thumbs.db, arquivos .part/.tmp,
    arquivos com 0 bytes (cópia interrompida) e subpastas vazias.

    Com incluir_marcador=False, o marcador .sem_dados é ignorado. Isso
    é usado na cópia: um ZIP válido ainda em Downloads tem prioridade
    sobre um marcador antigo.
    """

    if not pasta.is_dir():
        return False

    try:
        for item in pasta.iterdir():
            nome = item.name.lower()

            if nome in NOMES_IGNORADOS:
                continue

            if not incluir_marcador and nome == MARCADOR_SEM_DADOS:
                continue

            if nome.endswith(SUFIXOS_IGNORADOS):
                continue

            try:
                if item.is_dir():
                    # Subpasta vazia não conta como conteúdo.
                    if any(item.iterdir()):
                        return True
                    continue

                if item.stat().st_size == 0:
                    continue

            except OSError:
                continue

            return True

        return False

    except OSError:
        return False


def verificar_raizes() -> bool:
    """Confere se as pastas de rede estão acessíveis.

    Se o drive P: estiver desconectado, TODAS as datas pareceriam
    pendentes e o programa faria consultas à toa.
    """

    ok = True

    for nome, raiz in (
        ("GCE", GCE_ROOT),
        ("Whirlpool", WHIRLPOOL_ROOT),
    ):
        if not raiz.is_dir():
            print(f"[ERRO] Pasta {nome} inacessível: {raiz}")
            ok = False

    return ok


def gce_existe(edi: str, data: date) -> bool:
    """Regra GCE:

        Pasta não existe            -> consultar
        Pasta existe e está vazia   -> consultar
        Pasta com arquivo/subpasta  -> já processada
        Pasta com .sem_dados        -> já processada
    """

    return pasta_tem_conteudo(caminho_gce(edi, data))


# =========================================================
# VALIDAÇÃO RÁPIDA DE ZIP NO DESTINO
# =========================================================

# =========================================================
# PRE-CHECK WHIRLPOOL
# =========================================================

# Durante o pré-check, a mesma pasta de EDI é consultada uma vez por
# data. Sem cache, para 60 dias, a pasta seria lida 60 vezes pela rede.
# A chave é (edi, ano, mês) porque a pasta da Whirlpool é mensal.
_CACHE_WHIRLPOOL = {}
_CACHE_WHIRLPOOL_ATIVO = False
_CACHE_WHIRLPOOL_LOCK = Lock()


def _datas_zip_whirlpool(edi: str, data: date):
    """Retorna o conjunto de datas dos ZIPs VÁLIDOS da pasta mensal."""

    chave = (str(edi), data.year, data.month)

    with _CACHE_WHIRLPOOL_LOCK:
        if chave in _CACHE_WHIRLPOOL:
            return _CACHE_WHIRLPOOL[chave]

        datas = set()
        pasta = caminho_whirlpool(edi, data)

        if pasta.is_dir():
            for arquivo in pasta.glob("*.zip"):

                if not arquivo.is_file():
                    continue

                data_zip = extrair_data_do_zip(arquivo.name)

                if data_zip is None:
                    print(f"[AVISO] ZIP com nome fora do padrão: {arquivo}")
                    continue

                # Um ZIP de 0 byte (ou ilegível) não pode fazer a data
                # passar por processada.
                if not validar_zip(arquivo):
                    print(
                        f"[AVISO] ZIP vazio/ilegível ignorado: {arquivo}"
                    )
                    continue

                datas.add(data_zip)

        _CACHE_WHIRLPOOL[chave] = datas
        return datas


def whirlpool_zip_da_data_existe(edi: str, data: date) -> bool:
    """Verifica se já existe algum ZIP VÁLIDO daquela DATA na pasta
    do EDI. O código do nome do ZIP é ignorado.

    Apenas o nome não basta: um ZIP de 0 byte não pode impedir uma
    nova entrega da mesma data.
    """

    if _CACHE_WHIRLPOOL_ATIVO:
        return data in _datas_zip_whirlpool(edi, data)

    pasta = caminho_whirlpool(edi, data)

    if not pasta.is_dir():
        return False

    for arquivo in pasta.glob("*.zip"):

        if not arquivo.is_file():
            continue

        data_zip = extrair_data_do_zip(arquivo.name)

        if data_zip is None:
            print(f"[AVISO] ZIP com nome fora do padrão: {arquivo}")
            continue

        if data_zip != data:
            continue

        if not validar_zip(arquivo):
            print(
                f"[AVISO] ZIP vazio/ilegível ignorado: {arquivo}"
            )
            continue

        return True

    return False


def whirlpool_marcador_sem_dados(edi: str, data: date) -> bool:
    return caminho_marcador_whirlpool(edi, data).is_file()


# =========================================================
# PRE-CHECK GERAL
# =========================================================

def data_ja_processada(edi: str, data: date) -> bool:

    if edi in EDIS_WHIRLPOOL:
        return (
            whirlpool_zip_da_data_existe(edi, data)
            or whirlpool_marcador_sem_dados(edi, data)
        )

    return gce_existe(edi, data)


# =========================================================
# MONTAR FALTANTES
# =========================================================

def calcular_faltantes(edis, datas, workers=None):
    """Retorna {edi: [datas faltantes, ...]}.

    O acesso à unidade P: é lento, então as verificações são feitas
    em paralelo. O resultado final é sempre ordenado por data.
    """

    edis = [str(edi) for edi in edis]
    datas = list(datas)

    faltantes = {edi: [] for edi in edis}

    pares = [
        (edi, data)
        for edi in edis
        for data in datas
    ]

    total = len(pares)

    if total == 0:
        return faltantes

    # Em rede instável, menos workers evitam timeouts do SMB.
    workers = max(1, min(workers or config.WORKERS_PRECHECK, total))
    feitos = 0

    # A barra escreve só no console: o arquivo de log não fica cheio
    # de linhas reescritas. Sem console (Agendador de Tarefas), ela
    # fica inativa automaticamente.
    barra = BarraProgresso(total, prefixo="[PRÉ-CHECK] ")

    # O cache da Whirlpool só vale durante o pré-check; ao copiar, a
    # pasta pode ter mudado e o cache daria resultado desatualizado.
    global _CACHE_WHIRLPOOL_ATIVO, _CACHE_WHIRLPOOL

    with _CACHE_WHIRLPOOL_LOCK:
        _CACHE_WHIRLPOOL.clear()
        _CACHE_WHIRLPOOL_ATIVO = True

    try:

        with ThreadPoolExecutor(max_workers=workers) as executor:

            futuros = {
                executor.submit(data_ja_processada, edi, data): (edi, data)
                for edi, data in pares
            }

            for futuro in as_completed(futuros):

                edi, data = futuros[futuro]
                feitos += 1

                try:
                    processada = futuro.result()

                except Exception as erro:
                    barra.limpar()
                    print()
                    print(
                        f"[AVISO] Falha ao verificar "
                        f"EDI {edi} {data.strftime('%d/%m/%Y')}: "
                        f"{repr(erro)}"
                    )
                    processada = False

                if not processada:
                    faltantes[edi].append(data)

                barra.atualizar(
                    feitos,
                    f" | EDI {edi} | {data.strftime('%d/%m/%Y')}",
                )

    finally:
        with _CACHE_WHIRLPOOL_LOCK:
            _CACHE_WHIRLPOOL_ATIVO = False
            _CACHE_WHIRLPOOL.clear()

        barra.finalizar()

    for edi in edis:
        faltantes[edi].sort()

    return faltantes


# =========================================================
# RESUMO DO PRE-CHECK
# =========================================================

def mostrar_precheck(edis, datas, faltantes):
    total_existentes = 0
    total_faltantes = 0

    print()
    print("=" * 72)
    print("PRÉ-CHECK - DATAS JÁ PROCESSADAS")
    print("=" * 72)

    for edi in edis:

        falt = faltantes.get(edi, [])
        completos = len(datas) - len(falt)

        total_existentes += completos
        total_faltantes += len(falt)

        if not falt:
            print(
                f"{edi} -> "
                f"{completos}/{len(datas)} completos "
                f"-> nenhum download"
            )

        else:
            textos = [d.strftime("%d/%m") for d in falt]

            print(
                f"{edi} -> "
                f"{completos}/{len(datas)} completos "
                f"-> falta {', '.join(textos)}"
            )

    print()
    print(f"Total de consultas ao SSW: {total_faltantes}")
    print(f"Total já existentes: {total_existentes}")
    print(f"Total faltantes: {total_faltantes}")
    print("=" * 72)
    print()

    return total_existentes, total_faltantes


# =========================================================
# LER METADADOS DA EXECUÇÃO
# =========================================================

def ler_metadados(metadata_file) -> list:
    """Retorna os downloads registrados (edi, data, arquivo)."""

    arquivo_meta = Path(metadata_file)

    if not arquivo_meta.exists():
        return []

    registros = []

    with arquivo_meta.open("r", encoding="utf-8") as arquivo:

        for linha in arquivo:

            linha = linha.strip()

            if not linha:
                continue

            try:
                registros.append(json.loads(linha))

            except json.JSONDecodeError:
                print("[META] Linha inválida ignorada:", linha)

    return registros


# =========================================================
# CÓPIA SEGURA
# =========================================================

def copiar_seguro(origem: Path, destino_arquivo: Path) -> bool:
    """Copia para um arquivo .part e só renomeia no final.

    Assim, uma cópia interrompida nunca deixa um ZIP pela metade
    que faria a data parecer processada.
    """

    temporario = destino_arquivo.with_name(
        destino_arquivo.name + ".part"
    )

    try:
        shutil.copy2(origem, temporario)

        # Confere o tamanho antes de publicar o arquivo: uma cópia
        # truncada pela rede não pode parecer um ZIP válido.
        if temporario.stat().st_size != origem.stat().st_size:
            print(
                f"[ERRO] Cópia incompleta de {origem.name} "
                "(tamanho diferente do original)."
            )
            temporario.unlink()
            return False

        os.replace(temporario, destino_arquivo)
        return True

    except Exception as erro:
        print(
            f"[ERRO] Falha ao copiar {origem.name}: {repr(erro)}"
        )

        try:
            if temporario.exists():
                temporario.unlink()
        except OSError:
            pass

        return False


# =========================================================
# MARCAR DATA SEM DADOS
# =========================================================

def marcar_sem_dados(edi: str, data: date, mensagem: str = ""):
    """Marca uma data como já consultada quando o SSW 605 respondeu
    que não existem dados.

    GCE: cria a pasta do dia com o arquivo .sem_dados dentro.
    Whirlpool: cria .sem_dados/<AAAAMMDD> dentro da pasta do EDI.

    Em ambos os casos o pré-check passa a considerar a data pronta.
    """

    conteudo = f"SSW 605 sem dados em {datetime.now():%d/%m/%Y %H:%M:%S}\n"

    if mensagem:
        conteudo += f"Mensagem do SSW: {mensagem}\n"

    # -----------------------------------------------------
    # Whirlpool: não existe pasta por dia.
    # -----------------------------------------------------

    if edi in EDIS_WHIRLPOOL:

        marcador = caminho_marcador_whirlpool(edi, data)

        marcador.parent.mkdir(parents=True, exist_ok=True)
        marcador.write_text(conteudo, encoding="utf-8")

        print(
            f"[SEM DADOS] Marcador criado: "
            f"Whirlpool EDI {edi} | {data.strftime('%d/%m/%Y')}"
        )

        return marcador

    # -----------------------------------------------------
    # GCE
    # -----------------------------------------------------

    destino = caminho_gce(edi, data)

    if pasta_tem_conteudo(destino):
        return destino

    destino.mkdir(parents=True, exist_ok=True)

    marcador = destino / MARCADOR_SEM_DADOS
    marcador.write_text(conteudo, encoding="utf-8")

    print(
        f"[SEM DADOS] Marcador criado: "
        f"GCE EDI {edi} | {data.strftime('%d/%m/%Y')}"
    )

    return destino


# =========================================================
# ENVIAR DOWNLOADS
# =========================================================

def validar_zip(origem: Path) -> bool:
    """Verifica conteúdo e integridade do ZIP sem extrair arquivos."""

    try:
        with ZipFile(origem) as arquivo:
            if not any(
                not item.is_dir() and item.file_size > 0
                for item in arquivo.infolist()
            ):
                print(f"[ERRO] ZIP sem arquivos com conteúdo: {origem.name}")
                return False

            for item in arquivo.infolist():
                if item.is_dir():
                    continue
                # Usa a entrada, pois dois arquivos podem ter o mesmo nome.
                with arquivo.open(item) as entrada:
                    while entrada.read(1024 * 1024):
                        pass

    except (BadZipFile, OSError, RuntimeError, ErroDescompressao) as erro:
        print(f"[ERRO] ZIP ilegível: {origem.name} ({erro!r}).")
        return False

    return True


def marcador_sem_dados_existe(edi: str, data: date) -> bool:
    """True se a data está marcada como 'sem dados' na rede."""

    if edi in EDIS_WHIRLPOOL:
        return whirlpool_marcador_sem_dados(edi, data)

    return (caminho_gce(edi, data) / MARCADOR_SEM_DADOS).is_file()


def remover_marcador_sem_dados(edi: str, data: date) -> bool:
    """Remove o marcador .sem_dados depois que um ZIP real foi copiado.

    O ZIP confirmado é mais forte que a ausência de dados registrada
    antes; deixar o marcador faria o pré-check ignorar a data mesmo
    com o arquivo presente.
    """

    if edi in EDIS_WHIRLPOOL:
        marcador = caminho_marcador_whirlpool(edi, data)
        pasta_marcador = marcador.parent
    else:
        marcador = caminho_gce(edi, data) / MARCADOR_SEM_DADOS
        pasta_marcador = None

    if not marcador.is_file():
        return False

    try:
        marcador.unlink()

    except OSError as erro:
        print(
            "[AVISO] ZIP copiado, mas o marcador .sem_dados "
            f"não pôde ser removido: {repr(erro)}"
        )
        return False

    print(
        f"[SEM DADOS] Marcador removido: EDI {edi} | "
        f"{data.strftime('%d/%m/%Y')}"
    )

    # Na Whirlpool o marcador fica dentro da pasta .sem_dados; se ela
    # ficou vazia, pode sair também.
    if pasta_marcador is not None:
        try:
            if pasta_marcador.is_dir() and not any(pasta_marcador.iterdir()):
                pasta_marcador.rmdir()

        except OSError:
            pass

    return True


def _enviar_registro(downloads: Path, registro) -> str:
    """Processa um registro do metadata.

    Retorna "copiado", "ignorado", "zip_invalido" ou "erro".
    """

    try:
        edi = str(registro["edi"])
        data = date.fromisoformat(registro["data"])
        nome_arquivo = registro["arquivo"]

    except (KeyError, TypeError, ValueError):
        print("[ERRO] Registro inválido no metadata:", registro)
        return "erro"

    origem = downloads / nome_arquivo

    # -----------------------------------------------------
    # O destino é conferido ANTES do arquivo local.
    #
    # Se a data já está processada na rede, um ZIP local ausente
    # (porque já foi copiado e apagado de Downloads) NÃO é erro:
    # é só um registro antigo do metadata.
    # -----------------------------------------------------

    if edi in EDIS_WHIRLPOOL:

        if whirlpool_zip_da_data_existe(edi, data):
            print(
                f"[SKIP] Whirlpool EDI {edi} "
                f"{data.strftime('%d/%m/%Y')} "
                f"já possui ZIP dessa data."
            )
            return "ignorado"

        destino = caminho_whirlpool(edi, data)
        destino_arquivo = destino / nome_arquivo
        rotulo = "Whirlpool"

        if destino_arquivo.exists():

            if validar_zip(destino_arquivo):
                print(f"[SKIP] Arquivo já existe: {destino_arquivo}")
                return "ignorado"

            # Um arquivo de 0 byte com o mesmo nome não pode impedir
            # a entrega. copiar_seguro() substitui via os.replace().
            print(
                "[AVISO] ZIP existente está vazio/ilegível e será "
                f"substituído: {destino_arquivo}"
            )

    else:

        destino = caminho_gce(edi, data)
        destino_arquivo = destino / nome_arquivo
        rotulo = "GCE"

        # Conteúdo real = já processada. O marcador .sem_dados sozinho
        # NÃO bloqueia: se o ZIP ainda está em Downloads, ele tem
        # prioridade e o marcador é removido depois da cópia.
        if pasta_tem_conteudo(destino, incluir_marcador=False):
            print(
                f"[SKIP] GCE | EDI {edi} | "
                f"{data.strftime('%d/%m/%Y')} "
                f"-> pasta DIA já tem conteúdo real."
            )
            return "ignorado"

    # Só exige o arquivo local quando ainda há o que copiar.
    if not origem.is_file():

        # Registro antigo de uma data que já foi marcada como sem
        # dados: não há ZIP para copiar e o marcador continua válido.
        if marcador_sem_dados_existe(edi, data):
            print(
                f"[SKIP] {rotulo} | EDI {edi} | "
                f"{data.strftime('%d/%m/%Y')} "
                f"-> apenas marcador .sem_dados; ZIP local não existe."
            )
            return "ignorado"

        print(f"[ERRO] Arquivo não encontrado: {nome_arquivo}")
        return "erro"

    if not validar_zip(origem):
        return "zip_invalido"

    destino.mkdir(parents=True, exist_ok=True)

    print(
        f"[COPY] {rotulo} | EDI {edi} | "
        f"{data.strftime('%d/%m/%Y')}"
    )
    print(f"       {nome_arquivo}")

    if copiar_seguro(origem, destino_arquivo):
        remover_marcador_sem_dados(edi, data)
        return "copiado"

    return "erro"


def enviar_downloads(downloads_dir, metadata_file) -> dict:
    """Copia somente os arquivos registrados no metadata.

    Nunca move. Nunca apaga o original.

    GCE:
        Se a pasta DIA já tiver conteúdo real, NÃO copia.
        Marcador .sem_dados sozinho não bloqueia um ZIP pendente;
        ele é removido depois da cópia confirmada.

    Whirlpool:
        Se já existir ZIP da mesma DATA no destino, NÃO copia.
        Um ZIP pendente também remove o marcador daquela data.
    """

    downloads = Path(downloads_dir)
    registros = ler_metadados(metadata_file)

    if not registros:
        print("[ENVIO] Nenhum download para copiar.")

        return {
            "copiados": 0,
            "ignorados": 0,
            "erros": 0,
        }

    contagem = {
        "copiado": 0,
        "ignorado": 0,
        "erro": 0,
    }
    datas_copiadas = set()
    zips_invalidos = []

    print()
    print("=" * 72)
    print("COPIANDO DOWNLOADS")
    print("=" * 72)

    for registro in registros:

        # Uma falha em um registro (rede caindo, pasta inacessível)
        # não pode impedir a cópia dos demais.
        try:
            resultado = _enviar_registro(downloads, registro)

        except Exception as erro:
            print(
                "[ERRO] Falha ao processar registro:",
                registro,
                repr(erro),
            )
            resultado = "erro"

        if resultado in ("copiado", "zip_invalido"):
            chave = (str(registro["edi"]), date.fromisoformat(registro["data"]))
            if resultado == "copiado":
                datas_copiadas.add(chave)
            else:
                zips_invalidos.append(chave)
                continue

        contagem[resultado] += 1

    for chave in zips_invalidos:
        if chave in datas_copiadas:
            print(f"[ENVIO] EDI {chave[0]} | {chave[1]}: outro ZIP foi copiado.")
            contagem["ignorado"] += 1
        else:
            contagem["erro"] += 1

    print()
    print(f"Copiados: {contagem['copiado']}")
    print(f"Ignorados: {contagem['ignorado']}")
    print(f"Erros: {contagem['erro']}")
    print("=" * 72)

    return {
        "copiados": contagem["copiado"],
        "ignorados": contagem["ignorado"],
        "erros": contagem["erro"],
    }


# =========================================================
# LOG EM ARQUIVO
# =========================================================

class Tee:
    """Duplica tudo o que é escrito no terminal para um arquivo.

    Assim, execuções longas não perdem o histórico se a janela
    for fechada ou o programa travar.
    """

    def __init__(self, *destinos):
        self.destinos = destinos

    def write(self, texto):
        for destino in self.destinos:
            try:
                destino.write(texto)
                destino.flush()
            except Exception:
                pass

        return len(texto)

    def flush(self):
        for destino in self.destinos:
            try:
                destino.flush()
            except Exception:
                pass

    def isatty(self):
        return False

    @property
    def encoding(self):
        return getattr(self.destinos[0], "encoding", "utf-8")


def iniciar_log_em_arquivo(pasta=None, prefixo="ssw"):
    """Passa a gravar toda a saída do console em logs/<prefixo>_AAAAMMDD_HHMMSS.log."""

    global _ARQUIVO_LOG

    if _ARQUIVO_LOG is not None:
        return _ARQUIVO_LOG

    destino = Path(pasta) if pasta else config.LOG_DIR

    try:
        destino.mkdir(parents=True, exist_ok=True)

        arquivo = destino / (
            f"{prefixo}_{datetime.now():%Y%m%d_%H%M%S}.log"
        )

        manipulador = arquivo.open("w", encoding="utf-8", buffering=1)

    except Exception as erro:
        print(f"[LOG] Não foi possível criar o log: {repr(erro)}")
        return None

    sys.stdout = Tee(sys.__stdout__, manipulador)
    sys.stderr = Tee(sys.__stderr__, manipulador)

    _ARQUIVO_LOG = arquivo

    print(f"[LOG] Saída gravada em: {arquivo}")

    return arquivo


_ARQUIVO_LOG = None


# =========================================================
# VERIFICAÇÃO DE CONSOLE (USO INTERNO)
# =========================================================

_CONF_LIMPAR = "\033[2J\033[H"
_CONF_OCULTAR = "\033[?25l"
_CONF_MOSTRAR = "\033[?25h"

_CONF_VERDE = "\033[32m"
_CONF_VERDE_CLARO = "\033[92m"
_CONF_VERMELHO = "\033[91m"
_CONF_CIANO = "\033[36m"
_CONF_AMARELO = "\033[93m"
_CONF_CINZA = "\033[90m"
_CONF_RESET = "\033[0m"

_CONF_INTERVALO = 0.11
_CONF_INTERVALO_MIN = 0.06

_CONF_AJUSTES = {
    "cima": (0, -1),
    "baixo": (0, 1),
    "esquerda": (-1, 0),
    "direita": (1, 0),
}

_CONF_MAXIMO = 0


def _preparar_console():
    """Ativa as sequências de escape no console do Windows."""

    if os.name != "nt":
        return True

    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)
        modo = ctypes.c_uint32()

        if not kernel32.GetConsoleMode(handle, ctypes.byref(modo)):
            return False

        return bool(kernel32.SetConsoleMode(handle, modo.value | 0x0004))

    except Exception:
        return False


def _ler_entrada(msvcrt):
    """Lê uma entrada sem bloquear. Devolve None quando não há nada."""

    if not msvcrt.kbhit():
        return None

    tecla = msvcrt.getwch()

    if tecla in ("\x00", "\xe0"):
        return {
            "H": "cima",
            "P": "baixo",
            "K": "esquerda",
            "M": "direita",
        }.get(msvcrt.getwch())

    if tecla.lower() in ("q", "\x1b"):
        return "sair"

    return {
        "w": "cima",
        "s": "baixo",
        "a": "esquerda",
        "d": "direita",
    }.get(tecla.lower())


class _Trilha:
    """Estado da conferência, sem depender de console."""

    def __init__(self, colunas, linhas):
        self.colunas = colunas
        self.linhas = linhas

        meio_x = colunas // 2
        meio_y = linhas // 2

        self.trilha = [
            (meio_x, meio_y),
            (meio_x - 1, meio_y),
            (meio_x - 2, meio_y),
        ]
        self.sentido = (1, 0)
        self.ajuste = (1, 0)
        self.total = 0
        self.alvo = self._novo_alvo()
        self.encerrada = False
        self.completa = False

    def _novo_alvo(self):
        livres = [
            (x, y)
            for y in range(self.linhas)
            for x in range(self.colunas)
            if (x, y) not in self.trilha
        ]

        return random.choice(livres) if livres else None

    def ajustar(self, movimento):
        if (
            movimento[0] == -self.sentido[0]
            and movimento[1] == -self.sentido[1]
        ):
            return

        self.ajuste = movimento

    def avancar(self):
        self.sentido = self.ajuste

        cabeca = (
            self.trilha[0][0] + self.sentido[0],
            self.trilha[0][1] + self.sentido[1],
        )

        if not (
            0 <= cabeca[0] < self.colunas
            and 0 <= cabeca[1] < self.linhas
        ):
            self.encerrada = True
            return

        encontrou = cabeca == self.alvo
        corpo = self.trilha if encontrou else self.trilha[:-1]

        if cabeca in corpo:
            self.encerrada = True
            return

        self.trilha.insert(0, cabeca)

        if encontrou:
            self.total += 1
            self.alvo = self._novo_alvo()

            if self.alvo is None:
                self.completa = True
                self.encerrada = True

        else:
            self.trilha.pop()


def _area_conferencia():
    tamanho = shutil.get_terminal_size((80, 24))

    colunas = max(16, min(38, tamanho.columns - 8))
    linhas = max(8, min(16, tamanho.lines - 8))

    return colunas, linhas


def _renderizar(console, estado, maximo, adicionais=None):
    corpo = set(estado.trilha[1:])
    cabeca = estado.trilha[0]

    linhas = [
        f"{_CONF_CIANO}TOTAL {_CONF_AMARELO}{estado.total:>2}"
        f"{_CONF_RESET}{_CONF_CINZA}   MAX {_CONF_AMARELO}{maximo:>2}"
        f"{_CONF_RESET}",
        f"{_CONF_CIANO}+{'-' * estado.colunas}+{_CONF_RESET}",
    ]

    for y in range(estado.linhas):
        celulas = []

        for x in range(estado.colunas):
            if (x, y) == cabeca:
                celulas.append(f"{_CONF_VERDE_CLARO}@{_CONF_RESET}")
            elif (x, y) in corpo:
                celulas.append(f"{_CONF_VERDE}o{_CONF_RESET}")
            elif (x, y) == estado.alvo:
                celulas.append(f"{_CONF_VERMELHO}*{_CONF_RESET}")
            else:
                celulas.append(" ")

        linhas.append(
            f"{_CONF_CIANO}|{_CONF_RESET}"
            + "".join(celulas)
            + f"{_CONF_CIANO}|{_CONF_RESET}"
        )

    linhas.append(
        f"{_CONF_CIANO}+{'-' * estado.colunas}+{_CONF_RESET}"
    )
    linhas.append(f"{_CONF_CINZA}WASD/setas | Q encerra{_CONF_RESET}")

    if adicionais:
        linhas.extend(adicionais)

    console.write(_CONF_LIMPAR + "\n".join(linhas))
    console.flush()


def _aguardar_entrada(msvcrt):
    while msvcrt.kbhit():
        msvcrt.getwch()

    msvcrt.getwch()


def _executar_trilha(console, msvcrt, maximo):
    colunas, linhas = _area_conferencia()
    estado = _Trilha(colunas, linhas)

    while True:
        tecla = _ler_entrada(msvcrt)

        if tecla == "sair":
            return maximo, estado, "saiu"

        if tecla is not None:
            estado.ajustar(_CONF_AJUSTES[tecla])

        estado.avancar()

        maximo = max(maximo, estado.total)
        _renderizar(console, estado, maximo)

        if estado.encerrada:
            return (
                maximo,
                estado,
                "completa" if estado.completa else "fim",
            )

        intervalo = max(
            _CONF_INTERVALO_MIN,
            _CONF_INTERVALO - estado.total * 0.003,
        )
        time.sleep(intervalo)


def conferir_console():
    """Verificação opcional do console. Sem console, não faz nada."""

    global _CONF_MAXIMO

    console = sys.__stdout__

    if console is None:
        return

    if not _preparar_console():
        print("[CONSOLE] Este console nao suporta o modo interativo.")
        return

    try:
        import msvcrt

    except ImportError:
        print("[CONSOLE] Recurso disponivel apenas no Windows.")
        return

    try:
        console.write(_CONF_OCULTAR + _CONF_LIMPAR)
        console.flush()

        _CONF_MAXIMO, estado, motivo = _executar_trilha(
            console,
            msvcrt,
            _CONF_MAXIMO,
        )

        if motivo != "saiu":
            titulo = (
                "CONCLUIDO"
                if motivo == "completa"
                else "ENCERRADO"
            )

            adicionais = [
                "",
                f"{_CONF_AMARELO}{titulo}{_CONF_RESET}"
                f"{_CONF_CINZA}   TOTAL {estado.total}{_CONF_RESET}",
                f"{_CONF_CINZA}Qualquer tecla para retornar.{_CONF_RESET}",
            ]

            _renderizar(console, estado, _CONF_MAXIMO, adicionais)
            _aguardar_entrada(msvcrt)

    except KeyboardInterrupt:
        pass

    except Exception as erro:
        # Recurso opcional: uma falha aqui não pode parar a automação.
        print(f"[CONSOLE] Verificação indisponível: {erro!r}")

    finally:
        console.write(_CONF_MOSTRAR + _CONF_RESET + _CONF_LIMPAR)
        console.flush()
