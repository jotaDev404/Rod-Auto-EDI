"""Diagnóstico da tela branca do SSW.

Abre a URL de login com as MESMAS configurações do automacao_ssw e mostra:
  - URL final, título e readyState
  - tamanho/texto do body
  - frames e campos encontrados
  - mensagens do console, erros JavaScript e requisições falhas
  - status HTTP das respostas

Não faz login e não mexe no perfil de produção: usa um perfil separado.

Uso:
    python diagnostico_tela.py
    python diagnostico_tela.py --esperar 15
"""

import argparse
import sys
import time
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv
from playwright.sync_api import sync_playwright

import config


def main():
    # Console cp1252 não aceita alguns caracteres do HTML do SSW.
    for fluxo in (sys.stdout, sys.stderr):
        try:
            fluxo.reconfigure(errors="replace")
        except Exception:
            pass

    parser = argparse.ArgumentParser(
        description="Diagnóstico da tela branca do SSW (não faz login)."
    )
    parser.add_argument(
        "--esperar",
        type=int,
        default=8,
        help="segundos de espera após carregar a página (padrão: 8)",
    )
    parser.add_argument(
        "--url",
        default=config.SSW_URL_LOGIN,
        help="URL a abrir (padrão: URL de login do config.py)",
    )
    parser.add_argument(
        "--perfil",
        choices=["diagnostico", "producao"],
        default="diagnostico",
        help="qual perfil usar: separado (padrão) ou o da automação",
    )
    parser.add_argument(
        "--fechar",
        action="store_true",
        help="fecha o navegador logo após o diagnóstico (sem esperar 60s)",
    )
    args = parser.parse_args()

    load_dotenv(config.BASE_DIR / ".env")

    if args.perfil == "producao":
        perfil = config.PERFIL_NAVEGADOR
        if config.NAVEGADOR_CHANNEL:
            perfil = perfil.with_name(
                f"{perfil.name}_{config.NAVEGADOR_CHANNEL}"
            )
    else:
        perfil = config.BASE_DIR / ".chrome_ssw_diagnostico"
    console = []
    erros_js = []
    falhas_rede = []
    respostas = []

    print("=" * 72)
    print("DIAGNÓSTICO DA TELA BRANCA")
    print("=" * 72)
    print(f"URL: {args.url}")
    print(f"Canal: {config.NAVEGADOR_CHANNEL!r}")
    print(f"Args: {config.NAVEGADOR_ARGS}")
    print(f"Perfil: {perfil}")
    print()

    with sync_playwright() as playwright:
        opcoes = {
            "user_data_dir": str(perfil),
            "headless": False,
            "accept_downloads": True,
            "args": list(config.NAVEGADOR_ARGS),
        }

        canal = config.NAVEGADOR_CHANNEL
        if canal:
            try:
                context = playwright.chromium.launch_persistent_context(
                    channel=canal, **opcoes
                )
                print(f"Navegador: {canal}")
            except Exception as erro:
                print(f"Falha ao abrir {canal!r}: {erro!r}")
                print("Tentando Chromium bundled...")

                # Volta para o perfil sem sufixo de canal (o perfil de
                # um navegador não é reaproveitado por outro).
                if args.perfil == "producao":
                    perfil = config.PERFIL_NAVEGADOR
                else:
                    perfil = config.BASE_DIR / ".chrome_ssw_diagnostico"

                opcoes["user_data_dir"] = str(perfil)
                context = playwright.chromium.launch_persistent_context(**opcoes)
        else:
            context = playwright.chromium.launch_persistent_context(**opcoes)

        if context.pages:
            page = context.pages[0]
        else:
            page = context.new_page()

        page.on(
            "console",
            lambda msg: console.append(f"[{msg.type}] {msg.text}"),
        )
        page.on("pageerror", lambda exc: erros_js.append(str(exc)))
        page.on(
            "requestfailed",
            lambda req: falhas_rede.append(
                f"{req.method} {req.url} -> {req.failure}"
            ),
        )
        page.on(
            "response",
            lambda resp: respostas.append(f"{resp.status} {resp.url}"),
        )

        print("Navegando...")
        try:
            resposta = page.goto(
                args.url,
                wait_until="domcontentloaded",
                timeout=45000,
            )
            print(f"goto -> {resposta.status if resposta else '(sem resposta)'}")
        except Exception as erro:
            print(f"[ERRO] goto falhou: {erro!r}")

        print(f"Aguardando {args.esperar}s para o JavaScript renderizar...")
        page.wait_for_timeout(args.esperar * 1000)

        print()
        print("-" * 72)
        print("ESTADO DA PÁGINA")
        print("-" * 72)
        for rotulo, funcao in (
            ("URL final", lambda: page.url),
            ("Título", lambda: page.title()),
            (
                "readyState",
                lambda: page.evaluate("document.readyState"),
            ),
            (
                "Tamanho do HTML",
                lambda: f"{len(page.content())} caracteres",
            ),
            (
                "Tamanho do body",
                lambda: f"{len(page.evaluate('document.body ? document.body.innerHTML : \"\"'))} caracteres",
            ),
            (
                "Texto do body",
                lambda: repr(
                    page.evaluate(
                        "document.body ? document.body.innerText.slice(0, 800) : ''"
                    )
                ),
            ),
        ):
            try:
                print(f"{rotulo}: {funcao()}")
            except Exception as erro:
                print(f"{rotulo}: <erro: {erro!r}>")

        print()
        print("-" * 72)
        print("FRAMES")
        print("-" * 72)
        for i, frame in enumerate(page.frames):
            try:
                campos = frame.locator("input").count()
                nomes = frame.evaluate(
                    "() => Array.from(document.querySelectorAll('input'))"
                    ".slice(0, 20).map(i => i.name || i.id || '(sem nome)')"
                )
                texto = frame.evaluate(
                    "document.body ? document.body.innerText.slice(0, 300) : ''"
                )
                print(f"[{i}] {frame.url}")
                print(f"    inputs={campos} nomes={nomes}")
                print(f"    texto={texto!r}")
            except Exception as erro:
                print(f"[{i}] <erro ao inspecionar: {erro!r}>")

        print()
        print("-" * 72)
        print("CONSOLE")
        print("-" * 72)
        for linha in console[-30:] or ["(nenhuma mensagem)"]:
            print(linha)

        print()
        print("-" * 72)
        print("ERROS JAVASCRIPT")
        print("-" * 72)
        for linha in erros_js[-20:] or ["(nenhum erro)"]:
            print(linha)

        print()
        print("-" * 72)
        print("REQUISIÇÕES FALHAS")
        print("-" * 72)
        for linha in falhas_rede[-30:] or ["(nenhuma falha)"]:
            print(linha)

        print()
        print("-" * 72)
        print("RESPOSTAS HTTP")
        print("-" * 72)
        for linha in respostas[-40:] or ["(nenhuma resposta)"]:
            print(linha)

        destino = config.LOG_DIR / (
            f"diagnostico_tela_{datetime.now():%Y%m%d_%H%M%S}.png"
        )
        try:
            destino.parent.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(destino), full_page=True)
            print()
            print(f"Screenshot: {destino}")
        except Exception as erro:
            print(f"[AVISO] Não foi possível salvar screenshot: {erro!r}")

        if args.fechar:
            context.close()
        else:
            print()
            print(
                "Deixando o navegador aberto por 60s "
                "para você inspecionar..."
            )
            time.sleep(60)
            context.close()


if __name__ == "__main__":
    main()
