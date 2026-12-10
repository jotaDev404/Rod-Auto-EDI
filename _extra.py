"""Rotina interativa opcional de terminal, fora do fluxo de automação.

Não aparece no menu, no README nem no `--help`: é acionada apenas por
um atalho reservado na pergunta do período.
"""

import os
import random
import shutil
import sys
import time

# ---------------------------------------------------------
# CONTROLE DE TELA
# ---------------------------------------------------------

LIMPAR_TUDO = "\033[2J\033[H"
OCULTAR_CURSOR = "\033[?25l"
MOSTRAR_CURSOR = "\033[?25h"

VERDE = "\033[32m"
VERDE_CLARO = "\033[92m"
VERMELHO = "\033[91m"
CIANO = "\033[36m"
AMARELO = "\033[93m"
CINZA = "\033[90m"
RESET = "\033[0m"

INTERVALO_BASE = 0.11
INTERVALO_MIN = 0.06

_DIRECOES = {
    "cima": (0, -1),
    "baixo": (0, 1),
    "esquerda": (-1, 0),
    "direita": (1, 0),
}

_RECORDE = 0


def _habilitar_ansi():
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

        # ENABLE_VIRTUAL_TERMINAL_PROCESSING
        return bool(kernel32.SetConsoleMode(handle, modo.value | 0x0004))

    except Exception:
        return False


def _ler_tecla(msvcrt):
    """Lê uma tecla sem bloquear. Devolve None quando não há nada."""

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


class _Jogo:
    """Estado da partida, sem depender de console (facilita testar)."""

    def __init__(self, largura, altura):
        self.largura = largura
        self.altura = altura

        meio_x = largura // 2
        meio_y = altura // 2

        self.cobra = [
            (meio_x, meio_y),
            (meio_x - 1, meio_y),
            (meio_x - 2, meio_y),
        ]
        self.direcao = (1, 0)
        self.proxima = (1, 0)
        self.pontos = 0
        self.comida = self._sortear_comida()
        self.terminou = False
        self.venceu = False

    def _sortear_comida(self):
        livres = [
            (x, y)
            for y in range(self.altura)
            for x in range(self.largura)
            if (x, y) not in self.cobra
        ]

        return random.choice(livres) if livres else None

    def virar(self, direcao):
        # Não deixa a cobra voltar contra o próprio corpo.
        if (
            direcao[0] == -self.direcao[0]
            and direcao[1] == -self.direcao[1]
        ):
            return

        self.proxima = direcao

    def passo(self):
        self.direcao = self.proxima

        cabeca = (
            self.cobra[0][0] + self.direcao[0],
            self.cobra[0][1] + self.direcao[1],
        )

        if not (
            0 <= cabeca[0] < self.largura
            and 0 <= cabeca[1] < self.altura
        ):
            self.terminou = True
            return

        comeu = cabeca == self.comida
        corpo = self.cobra if comeu else self.cobra[:-1]

        if cabeca in corpo:
            self.terminou = True
            return

        self.cobra.insert(0, cabeca)

        if comeu:
            self.pontos += 1
            self.comida = self._sortear_comida()

            if self.comida is None:
                self.venceu = True
                self.terminou = True

        else:
            self.cobra.pop()


def _dimensoes():
    tamanho = shutil.get_terminal_size((80, 24))

    largura = max(16, min(38, tamanho.columns - 8))
    altura = max(8, min(16, tamanho.lines - 8))

    return largura, altura


def _desenhar(console, jogo, recorde, extras=None):
    corpo = set(jogo.cobra[1:])
    cabeca = jogo.cobra[0]

    linhas = [
        f"{CIANO}PONTOS {AMARELO}{jogo.pontos:>2}{RESET}"
        f"{CINZA}   REC {AMARELO}{recorde:>2}{RESET}",
        f"{CIANO}+{'-' * jogo.largura}+{RESET}",
    ]

    for y in range(jogo.altura):
        celulas = []

        for x in range(jogo.largura):
            if (x, y) == cabeca:
                celulas.append(f"{VERDE_CLARO}@{RESET}")
            elif (x, y) in corpo:
                celulas.append(f"{VERDE}o{RESET}")
            elif (x, y) == jogo.comida:
                celulas.append(f"{VERMELHO}*{RESET}")
            else:
                celulas.append(" ")

        linhas.append(
            f"{CIANO}|{RESET}"
            + "".join(celulas)
            + f"{CIANO}|{RESET}"
        )

    linhas.append(f"{CIANO}+{'-' * jogo.largura}+{RESET}")
    linhas.append(f"{CINZA}WASD/setas | Q sai{RESET}")

    if extras:
        linhas.extend(extras)

    console.write(LIMPAR_TUDO + "\n".join(linhas))
    console.flush()


def _esperar_tecla(msvcrt):
    while msvcrt.kbhit():
        msvcrt.getwch()

    msvcrt.getwch()


def _partida(console, msvcrt, recorde):
    largura, altura = _dimensoes()
    jogo = _Jogo(largura, altura)

    while True:
        tecla = _ler_tecla(msvcrt)

        if tecla == "sair":
            return recorde, jogo, "saiu"

        if tecla is not None:
            jogo.virar(_DIRECOES[tecla])

        jogo.passo()

        recorde = max(recorde, jogo.pontos)
        _desenhar(console, jogo, recorde)

        if jogo.terminou:
            return recorde, jogo, "venceu" if jogo.venceu else "fim"

        intervalo = max(
            INTERVALO_MIN,
            INTERVALO_BASE - jogo.pontos * 0.003,
        )
        time.sleep(intervalo)


def abrir_extra():
    """Abre a rotina interativa. Sem console, não faz nada."""

    global _RECORDE

    console = sys.__stdout__

    if console is None:
        return

    if not _habilitar_ansi():
        print("[EXTRA] Este console nao suporta o modo interativo.")
        return

    try:
        import msvcrt

    except ImportError:
        print("[EXTRA] Recurso disponivel apenas no Windows.")
        return

    try:
        console.write(OCULTAR_CURSOR + LIMPAR_TUDO)
        console.flush()

        _RECORDE, jogo, motivo = _partida(console, msvcrt, _RECORDE)

        if motivo != "saiu":
            titulo = "VOCE VENCEU!" if motivo == "venceu" else "GAME OVER"

            extras = [
                "",
                f"{AMARELO}{titulo}{RESET}"
                f"{CINZA}   PONTOS {jogo.pontos}{RESET}",
                f"{CINZA}Qualquer tecla para voltar.{RESET}",
            ]

            _desenhar(console, jogo, _RECORDE, extras)
            _esperar_tecla(msvcrt)

    except KeyboardInterrupt:
        pass

    except Exception as erro:
        # O extra é opcional: uma falha aqui não pode derrubar a automação.
        print(f"[EXTRA] Modo interativo indisponível: {erro!r}")

    finally:
        console.write(MOSTRAR_CURSOR + RESET + LIMPAR_TUDO)
        console.flush()
