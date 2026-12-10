"""Automação SSW - opção 605.

Uso interativo (sem argumentos):
    python main.py

Uso para agendamento (sem perguntas e sem pausas):
    python main.py --auto --modo d --headless
"""

import argparse
import sys
import time
from datetime import date, timedelta
from pathlib import Path

import config
from ssw_605 import SSW605, eh_erro_de_rede
from utils import (
    EDIS,
    barra_texto,
    calcular_faltantes,
    conferir_console,
    enviar_downloads,
    formatar_duracao,
    gerar_datas,
    iniciar_log_em_arquivo,
    ler_metadados,
    marcar_sem_dados,
    mostrar_precheck,
    parse_data,
    semana_passada,
    verificar_raizes,
)

# Vira False com --auto: nenhuma pergunta e nenhuma pausa.
INTERATIVO = True

# Código numérico interno de conferência do console.
_CODIGO_CONFERENCIA = 0x47


# =========================================================
# ENTRADA / ARGUMENTOS
# =========================================================

def criar_parser():
    parser = argparse.ArgumentParser(
        description="Automação SSW - opção 605 (ZIPs por EDI e data).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Modos:\n"
            "  s = semana passada (7 dias)\n"
            "  q = últimos 14 dias\n"
            "  d = últimos 60 dias\n"
            "  m = mês atual até ontem\n"
            "  n = manual (informe --de e --ate)\n"
            "\n"
            "Exemplos:\n"
            "  python main.py\n"
            "  python main.py --modo d --headless --auto\n"
            "  python main.py --modo n --de 01/08/2026 --ate 15/08/2026\n"
        ),
    )

    parser.add_argument(
        "--modo",
        choices=["s", "q", "d", "m", "n"],
        help="Período a consultar (sem --modo, o programa pergunta).",
    )
    parser.add_argument(
        "--de",
        help="Data inicial do modo manual (DD/MM/AAAA).",
    )
    parser.add_argument(
        "--ate",
        help="Data final do modo manual (DD/MM/AAAA).",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="Executa o navegador sem interface gráfica.",
    )
    parser.add_argument(
        "--auto",
        action="store_true",
        help="Não faz perguntas nem pausas (para agendamento).",
    )
    parser.add_argument(
        "--sem-log",
        action="store_true",
        help="Não grava a saída em logs/.",
    )

    return parser


def pausar(mensagem="Aperte ENTER para finalizar..."):
    if not INTERATIVO:
        return

    try:
        input(mensagem)
    except EOFError:
        pass


def perguntar_semana():
    while True:
        resposta = input(
            "\nS = Semana passada | Q = Últimos 14 dias | "
            "D = Últimos 60 dias | M = Mês atual até ontem | "
            "N = Manual: "
        ).strip().upper()

        if resposta in ("S", "Q", "D", "M", "N"):
            return resposta.lower()

        # Verificação interna do console, usada pelo suporte.
        if resposta == chr(_CODIGO_CONFERENCIA):
            conferir_console()
            continue

        print("Digite somente S, Q, D, M ou N.")


def obter_datas_manual():
    print()
    print("=" * 72)
    print("MODO MANUAL - TODOS OS EDIs")
    print("=" * 72)

    while True:
        try:
            data_inicial = parse_data(
                input("Data inicial (DD/MM/AAAA): ")
            )
            break
        except ValueError as erro:
            print(f"Erro: {erro}")

    while True:
        try:
            data_final = parse_data(
                input("Data final (DD/MM/AAAA): ")
            )

            if data_final < data_inicial:
                print(
                    "Erro: a data final não pode ser "
                    "anterior à data inicial."
                )
                continue

            break
        except ValueError as erro:
            print(f"Erro: {erro}")

    return list(gerar_datas(data_inicial, data_final))


def resolver_periodo(argumentos):
    """Devolve (lista de datas, descrição do período)."""

    modo = argumentos.modo

    if modo is None:
        if not INTERATIVO:
            raise ValueError(
                "Com --auto é obrigatório informar --modo s|q|d|m|n."
            )

        modo = perguntar_semana()

    hoje = date.today()
    final = hoje - timedelta(days=1)

    if modo == "s":
        return semana_passada(), "SEMANA PASSADA"

    if modo == "q":
        return (
            list(gerar_datas(final - timedelta(days=13), final)),
            "REVISÃO DOS ÚLTIMOS 14 DIAS",
        )

    if modo == "d":
        return (
            list(gerar_datas(final - timedelta(days=59), final)),
            "REVISÃO DOS ÚLTIMOS 60 DIAS",
        )

    if modo == "m":
        inicial = hoje.replace(day=1)

        if final < inicial:
            print()
            print("Hoje é o primeiro dia do mês.")
            print(
                "Ainda não existem dias anteriores "
                "para revisar neste mês."
            )
            print()

            return [], "MÊS ATUAL ATÉ ONTEM"

        return (
            list(gerar_datas(inicial, final)),
            "MÊS ATUAL ATÉ ONTEM",
        )

    # -----------------------------------------------------
    # Manual
    # -----------------------------------------------------

    if argumentos.de or argumentos.ate:

        if not (argumentos.de and argumentos.ate):
            raise ValueError(
                "No modo manual informe as duas datas: --de e --ate."
            )

        data_inicial = parse_data(argumentos.de)
        data_final = parse_data(argumentos.ate)

        if data_final < data_inicial:
            raise ValueError(
                "A data final não pode ser anterior à data inicial."
            )

        return (
            list(gerar_datas(data_inicial, data_final)),
            "PERÍODO MANUAL",
        )

    if not INTERATIVO:
        raise ValueError(
            "Com --auto e --modo n informe --de e --ate."
        )

    return obter_datas_manual(), "PERÍODO MANUAL"


# =========================================================
# PREPARAÇÃO
# =========================================================

def preparar_execucao():
    """Recupera ZIPs de uma execução anterior e inicia um novo metadata.

    Antes o arquivo era apagado, e os ZIPs baixados mas ainda não
    copiados ficavam órfãos na pasta Downloads.
    """

    metadata = config.METADATA_FILE

    if not metadata.exists():
        return True

    try:
        pendentes = ler_metadados(metadata)
    except (OSError, UnicodeError) as erro:
        print("[INIT] Falha ao ler o metadata anterior:", repr(erro))
        return False

    if pendentes:
        print()
        print(
            f"[INIT] {len(pendentes)} download(s) de uma execução "
            "anterior serão recuperados."
        )

        try:
            envio = enviar_downloads(config.DOWNLOADS_DIR, metadata)
            if envio["erros"]:
                print("[INIT] Há cópias pendentes. O metadata foi preservado.")
                return False

        except Exception as erro:
            print(
                "[INIT] Falha ao recuperar downloads anteriores:",
                repr(erro),
            )

            return False

    backup = metadata.with_name(metadata.name + ".bak")

    try:
        metadata.replace(backup)
        print(f"[INIT] Metadata anterior arquivado em {backup.name}")

    except OSError as erro:
        print(
            "[INIT] Não foi possível arquivar o metadata anterior:",
            repr(erro),
        )

    return True


# =========================================================
# PRÉ-CHECK
# =========================================================

def montar_consultas(datas, descricao):
    """Mostra o período, faz o pré-check e devolve apenas as
    combinações EDI/data que precisam ser consultadas.

    Retorna None se não há nada a consultar.
    """

    if not datas:
        print("Nenhuma data para consultar.")
        return None

    print()
    print(descricao)
    print(
        f"Período: {datas[0].strftime('%d/%m/%Y')} "
        f"até {datas[-1].strftime('%d/%m/%Y')}"
    )
    print(f"Total de dias: {len(datas)}")
    print(f"EDIs: {len(EDIS)}")
    print(f"Combinações possíveis: {len(datas) * len(EDIS)}")
    print()

    print("Fazendo pré-check antes de abrir o SSW...")

    faltantes = calcular_faltantes(EDIS, datas)

    _, total_faltantes = mostrar_precheck(EDIS, datas, faltantes)

    if total_faltantes == 0:
        print("Tudo já está processado.")
        print("O SSW não será aberto.")
        print()
        pausar()
        return None

    return {
        edi: datas_faltantes
        for edi, datas_faltantes in faltantes.items()
        if datas_faltantes
    }


def mostrar_consultas(consultas):
    print()
    print("=" * 72)
    print("CONSULTAS QUE SERÃO FEITAS NO SSW")
    print("=" * 72)

    total = sum(len(lista) for lista in consultas.values())

    for edi, lista_datas in consultas.items():
        for data in lista_datas:
            print(f"EDI {edi} -> {data.strftime('%d/%m/%Y')}")

    print()
    print(f"Total de consultas: {total}")
    print("=" * 72)
    print()


# =========================================================
# EXECUÇÃO NO SSW
# =========================================================

def consultar_com_retry(ssw, edi, data):
    """Repete falhas transitórias de uma consulta.

    - timeout do SSW;
    - download cancelado no meio (ZIP grande);
    - tela 605 fechada;
    - exceção do navegador, inclusive queda de Wi-Fi/internet.

    Falhas de rede esperam mais antes de repetir, dando tempo para a
    conexão voltar.
    """

    tentativas = max(1, config.TENTATIVAS_POR_CONSULTA)

    resultado = None

    for tentativa in range(1, tentativas + 1):

        # A primeira tentativa usa o tempo normal; as repetições
        # esperam mais, porque o ZIP grande pode demorar a começar.
        timeout = (
            None
            if tentativa == 1
            else config.TIMEOUT_RESULTADO_RETRY
        )

        try:
            resultado = ssw.gerar_dia(edi, data, timeout=timeout)

        except Exception as erro:
            # Não deixa a exceção derrubar a consulta: vira um
            # resultado que o retry (e o resumo) sabem tratar.
            resultado = {
                "status": "excecao",
                "mensagem": repr(erro),
                "arquivo": None,
                "rede": eh_erro_de_rede(erro),
            }

        status = resultado["status"]
        falha_rede = status == "excecao" and resultado.get("rede")

        # Falhas transitórias que valem uma nova tentativa:
        #  - timeout: o SSW não respondeu a tempo;
        #  - erro_download com "canceled": ZIP grande cancelado;
        #  - pagina_fechada: a próxima tentativa reabre a tela 605;
        #  - excecao: erro do navegador (rede, frame, aba fechada).
        retentar = status in (
            "timeout",
            "pagina_fechada",
            "excecao",
        ) or (
            status == "erro_download"
            and "canceled" in str(resultado.get("mensagem", "")).lower()
        )

        if not retentar:
            return resultado

        if tentativa < tentativas:

            motivos = {
                "timeout": "Sem resposta",
                "pagina_fechada": "Tela 605 fechada",
                "erro_download": "Download cancelado",
                "excecao": (
                    "Falha de conexão"
                    if falha_rede
                    else "Erro na consulta"
                ),
            }
            motivo = motivos.get(status, "Falha transitória")

            if falha_rede:
                pausa = config.ESPERA_RECONEXAO_SEGUNDOS
                print(
                    f"[RETRY] {motivo} (tentativa {tentativa}/"
                    f"{tentativas}); verifique o Wi-Fi. "
                    f"Aguardando {pausa}s..."
                )
            else:
                pausa = config.ESPERA_ENTRE_TENTATIVAS
                print(
                    f"[RETRY] {motivo} (tentativa {tentativa}/"
                    f"{tentativas}); repetindo a consulta..."
                )

            time.sleep(pausa)

    return resultado


def executar_ssw(consultas, headless=config.HEADLESS):
    """Consulta o SSW e devolve a lista de pendências.

    Cada pendência é (edi, data, motivo) e será tentada de novo na
    próxima execução, porque não gera marcador nem ZIP no servidor.
    """

    falhas = []

    if not consultas:
        print("[SSW] Nenhuma consulta necessária.")
        return falhas

    ssw = None

    try:
        ssw = SSW605(
            downloads_dir=config.DOWNLOADS_DIR,
            metadata_file=config.METADATA_FILE,
            headless=headless,
        )

        ssw.abrir()
        ssw.acessar_ssw()

        tarefas = [
            (edi, data)
            for edi, lista_datas in consultas.items()
            for data in lista_datas
        ]

        total = len(tarefas)
        processadas = 0
        inicio = time.time()
        falhas_rede_seguidas = 0

        print()
        print("=" * 72)
        print(f"INICIANDO SSW - {total} CONSULTA(S)")
        print("=" * 72)

        for indice, (edi, data) in enumerate(tarefas):

            contador = indice + 1
            processadas = contador
            inicio_consulta = time.time()

            print()
            print("-" * 72)
            print(
                f"{barra_texto(contador, total)} "
                f"| EDI {edi} | {data.strftime('%d/%m/%Y')}"
            )
            print("-" * 72)

            try:
                resultado = consultar_com_retry(ssw, edi, data)

            except Exception as erro:
                print("[ERRO] Consulta falhou:", repr(erro))
                falhas.append((edi, data, f"exceção: {erro!r}"))
                resultado = None

            falha_de_rede = False

            if resultado is not None:
                status = resultado["status"]

                if status == "download":
                    nome = Path(
                        resultado.get("arquivo") or ""
                    ).name
                    print(f"[OK] ZIP baixado: {nome}")

                elif status == "sem_dados":
                    try:
                        marcar_sem_dados(
                            edi,
                            data,
                            resultado.get("mensagem", ""),
                        )
                    except Exception as erro:
                        print(
                            "[ERRO] Não foi possível marcar "
                            "a data como sem dados:",
                            repr(erro),
                        )
                        falhas.append(
                            (edi, data, f"marcação falhou: {erro!r}")
                        )

                elif status == "timeout":
                    print(
                        "[TIMEOUT] Não foi possível confirmar "
                        "o resultado."
                    )
                    falhas.append((edi, data, "timeout"))

                elif status == "erro_dialogo":
                    print(
                        "[ERRO SSW]",
                        resultado.get("mensagem") or "(sem texto)",
                    )
                    falhas.append(
                        (
                            edi,
                            data,
                            "mensagem de erro do SSW: "
                            f"{resultado.get('mensagem') or '(sem texto)'}",
                        )
                    )

                elif status == "pagina_fechada":
                    print(
                        "[ERRO] A tela 605 foi fechada; "
                        "a próxima consulta tenta reabrir."
                    )
                    falhas.append(
                        (edi, data, "a tela 605 foi fechada")
                    )

                elif status == "excecao":
                    falha_de_rede = bool(resultado.get("rede"))
                    print(
                        "[ERRO] Consulta falhou:",
                        resultado.get("mensagem"),
                    )
                    falhas.append(
                        (
                            edi,
                            data,
                            f"exceção: {resultado.get('mensagem')}",
                        )
                    )

                else:
                    print(
                        "[ERRO] Falha no download:",
                        resultado.get("mensagem") or status,
                    )
                    falhas.append(
                        (
                            edi,
                            data,
                            f"download: {resultado.get('mensagem') or status}",
                        )
                    )

            print(
                f"[TEMPO] consulta {time.time() - inicio_consulta:.1f}s"
                f" | decorrido {formatar_duracao(time.time() - inicio)}"
            )

            falhas_rede_seguidas = (
                falhas_rede_seguidas + 1 if falha_de_rede else 0
            )

            if falhas_rede_seguidas >= config.LIMITE_FALHAS_REDE:
                restantes = tarefas[indice + 1:]

                if restantes:
                    print()
                    print(
                        f"[REDE] {falhas_rede_seguidas} falhas de conexão "
                        "seguidas. Interrompendo para não repetir "
                        "consultas sem internet."
                    )

                    for edi_restante, data_restante in restantes:
                        falhas.append(
                            (
                                edi_restante,
                                data_restante,
                                "rede indisponível (não executada)",
                            )
                        )

                break

        print()
        print(
            f"{barra_texto(processadas, total)} "
            "CONSULTAS PROCESSADAS"
        )

    finally:
        if ssw is not None:
            ssw.fechar()

    return falhas


# =========================================================
# ETAPA FINAL
# =========================================================

def copiar_downloads():
    print()
    print("=" * 72)
    print("ETAPA FINAL - CÓPIA DOS ZIPs")
    print("=" * 72)

    # Se a rede caiu (Wi-Fi/P:), nem tenta copiar: os ZIPs continuam
    # registrados no metadata e são recuperados na próxima execução.
    if not verificar_raizes():
        print()
        print(
            "[ERRO] Rede indisponível: os ZIPs baixados ficam "
            "registrados para a próxima execução."
        )
        return {
            "copiados": 0,
            "ignorados": 0,
            "erros": 1,
        }

    try:
        return enviar_downloads(
            config.DOWNLOADS_DIR,
            config.METADATA_FILE,
        )

    except Exception as erro:
        print("[ERRO] Falha ao copiar ZIPs:", repr(erro))

        return {
            "copiados": 0,
            "ignorados": 0,
            "erros": 1,
        }


def mostrar_resumo(falhas, envio, duracao, interrompido=False) -> int:
    """Imprime o resumo final e devolve o código de saída."""

    print()
    print("=" * 72)
    print("EXECUÇÃO FINALIZADA")
    print("=" * 72)
    print()
    print(f"Duração:            {formatar_duracao(duracao)}")
    print(f"ZIPs copiados:      {envio.get('copiados', 0)}")
    print(f"ZIPs ignorados:     {envio.get('ignorados', 0)}")
    print(f"Erros de cópia:     {envio.get('erros', 0)}")
    print(f"Consultas pendentes: {len(falhas)}")

    if falhas:
        print()
        print("Pendências (serão tentadas de novo na próxima execução):")

        for edi, data, motivo in falhas:
            quando = data.strftime("%d/%m/%Y") if data else "-"
            print(f"  - EDI {edi or '-'} | {quando} | {motivo}")

    if interrompido:
        print()
        print(
            "ATENÇÃO: a execução foi interrompida. As consultas que "
            "ainda não tinham sido feitas NÃO foram realizadas."
        )

    total_erros = envio.get("erros", 0) + len(falhas)

    print()

    if total_erros == 0 and not interrompido:
        print("TODOS OS ARQUIVOS FORAM GUARDADOS CORRETAMENTE.")
        print("As datas sem dados também foram marcadas corretamente.")
        return 0

    print("ATENÇÃO: a execução terminou com pendências.")

    if total_erros:
        print(f"Total de problemas: {total_erros}")

    if interrompido:
        print(
            "A execução foi interrompida antes do fim; rode novamente "
            "para concluir as consultas restantes."
        )

    print(
        "Rode o mesmo comando novamente: o pré-check pula o que já "
        "está pronto e tenta somente o que falta."
    )
    print(
        "Confira as mensagens acima antes de considerar "
        "a execução concluída."
    )

    return 1


# =========================================================
# PRINCIPAL
# =========================================================

def main(argv=None) -> int:
    global INTERATIVO

    # Console cp1252 não consegue escrever "->": troca o erro por "?"
    # em vez de derrubar o programa quando a saída é redirecionada.
    for fluxo in (sys.stdout, sys.stderr):
        try:
            fluxo.reconfigure(errors="replace")
        except Exception:
            pass

    argumentos = criar_parser().parse_args(argv)
    INTERATIVO = not argumentos.auto

    inicio = time.time()

    if not argumentos.sem_log:
        iniciar_log_em_arquivo()

    print()
    print("=" * 72)
    print("AUTOMAÇÃO SSW - OPÇÃO 605")
    print("=" * 72)

    if not verificar_raizes():
        print()
        print("Verifique a conexão com o drive P: e tente de novo.")
        print()
        pausar()
        return 2

    recuperacao_ok = preparar_execucao()

    try:
        datas, descricao = resolver_periodo(argumentos)

    except ValueError as erro:
        print(f"[ERRO] {erro}")
        pausar()
        return 2

    consultas = montar_consultas(datas, descricao)

    if consultas is None:
        if not recuperacao_ok:
            print("[ERRO] Ainda há downloads pendentes de execuções anteriores.")
            return 1
        return 0

    mostrar_consultas(consultas)

    falhas = []
    envio = {
        "copiados": 0,
        "ignorados": 0,
        "erros": 0,
    }
    interrompido = False

    try:
        falhas = executar_ssw(
            consultas,
            headless=argumentos.headless or config.HEADLESS,
        )

    except KeyboardInterrupt:
        print()
        print("[STOP] Execução interrompida pelo usuário.")
        interrompido = True

    except Exception as erro:
        print()
        print("[ERRO GERAL]", repr(erro))
        falhas.append(("", None, f"erro geral: {erro!r}"))

    finally:
        envio = copiar_downloads()

    codigo = mostrar_resumo(
        falhas,
        envio,
        time.time() - inicio,
        interrompido=interrompido,
    )

    pausar()

    return codigo


if __name__ == "__main__":
    sys.exit(main())
