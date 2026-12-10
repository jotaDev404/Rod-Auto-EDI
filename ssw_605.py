"""Automação da opção 605 do SSW (um ZIP por EDI/data)."""

import json
import os
import time
import unicodedata
from datetime import date
from pathlib import Path

from dotenv import load_dotenv
from playwright.sync_api import sync_playwright

import config
from utils import Spinner, extrair_data_do_zip, extrair_edi_do_zip


def normalizar(texto: str) -> str:
    """Maiúsculas, sem acento e com espaços simples (para comparar mensagens)."""

    sem_acento = "".join(
        caractere
        for caractere in unicodedata.normalize("NFD", texto)
        if unicodedata.category(caractere) != "Mn"
    )

    return " ".join(sem_acento.upper().split())


def contem_alguma(texto: str, termos) -> bool:
    return any(termo in texto for termo in termos)


def mensagem_sem_dados(texto: str) -> bool:
    """True apenas quando a mensagem INTEIRA confirma ausência de dados.

    A comparação por trecho deixava mensagens como "EDI NAO ENCONTRADO"
    passarem por "sem dados", marcando a data como processada para
    sempre. Aqui só valem os textos confirmados em config.py.
    """

    chave = normalizar(texto).rstrip(" .;:!?")

    return any(
        chave == normalizar(termo).rstrip(" .;:!?")
        for termo in config.MENSAGENS_SEM_DADOS
    )


# Trechos que aparecem quando o navegador perde a conexão (Wi-Fi,
# internet, DNS). Usados só para decidir a mensagem e a pausa maior.
SINAIS_REDE = (
    "err_internet_disconnected",
    "err_connection",
    "err_name_not_resolved",
    "err_network_changed",
    "err_address_unreachable",
    "err_timed_out",
    "net::err",
    "econnreset",
    "econnaborted",
    "connection reset",
    "connection aborted",
    "connection closed",
    "target page, context or browser has been closed",
    "page crashed",
    "download.save_as: canceled",
)


def eh_erro_de_rede(erro) -> bool:
    """True quando a mensagem do erro indica perda de conexão."""

    texto = f"{erro!r} {erro}".lower()
    return any(sinal in texto for sinal in SINAIS_REDE)


class SSW605:

    URL_LOGIN = config.SSW_URL_LOGIN
    URL_605 = config.SSW_URL_605

    SEL_MENU = 'input[name="f3"][maxlength="3"]'
    SEL_EDI = 'input[name="f1"][maxlength="5"]'
    SEL_DATA = 'input[name="f2"][dt="1"]'
    SEL_DIALOGO = "a.dialog"

    def __init__(
        self,
        downloads_dir=config.DOWNLOADS_DIR,
        metadata_file=config.METADATA_FILE,
        headless=config.HEADLESS,
        timeout_resultado=config.TIMEOUT_RESULTADO,
    ):
        load_dotenv(config.BASE_DIR / ".env")

        self.downloads_dir = Path(downloads_dir)
        self.downloads_dir.mkdir(parents=True, exist_ok=True)

        self.metadata_file = Path(metadata_file)
        self.metadata_file.parent.mkdir(parents=True, exist_ok=True)

        self.headless = headless
        self.timeout_resultado = timeout_resultado

        self.dominio = os.getenv("SSW_DOMINIO")
        self.cpf = os.getenv("SSW_CPF")
        self.usuario = os.getenv("SSW_USUARIO")
        self.senha = os.getenv("SSW_SENHA")

        if not all([self.dominio, self.cpf, self.usuario, self.senha]):
            raise RuntimeError(
                "Credenciais do SSW não encontradas no .env "
                f"({config.BASE_DIR / '.env'})."
            )

        self.perfil = config.PERFIL_NAVEGADOR

        # Um binário diferente (Chrome/Edge) não deve reaproveitar o perfil
        # criado pelo Chromium bundled: isso também pode gerar janela branca.
        if config.NAVEGADOR_CHANNEL:
            self.perfil = self.perfil.with_name(
                f"{self.perfil.name}_{config.NAVEGADOR_CHANNEL}"
            )

        self.playwright = None
        self.context = None
        self.page = None

        # Uma única página/frame da 605 durante toda a execução.
        self.pagina_605 = None
        self.frame_605 = None
        self._pagina_listener = None

        # Consulta atual.
        self.edi_atual = None
        self.data_atual = None

        # Download capturado pelo evento.
        self.download_pendente = None

        # Observação da fase de login (WAF / tela branca).
        self._waf_visto = False
        self._eventos_waf = []
        self._erros_js = []

    # =========================================================
    # NAVEGADOR
    # =========================================================

    def abrir(self):
        print("[SSW] Abrindo navegador...")

        self.playwright = sync_playwright().start()

        opcoes = {
            "user_data_dir": str(self.perfil),
            "headless": self.headless,
            "accept_downloads": True,
            "slow_mo": 200,
            "args": list(config.NAVEGADOR_ARGS),
        }

        canal = config.NAVEGADOR_CHANNEL

        if canal:
            try:
                self.context = (
                    self.playwright.chromium.launch_persistent_context(
                        channel=canal, **opcoes
                    )
                )
                print(f"[SSW] Navegador: {canal} (instalado no Windows).")

            except Exception as erro:
                print(f"[SSW] Não foi possível abrir o {canal!r}: {erro!r}")
                print("[SSW] Tentando com o Chromium bundled do Playwright...")

                # Se o Chrome nem chegou a criar o perfil, volta para o
                # perfil original do Chromium antes de tentar de novo.
                self.perfil = config.PERFIL_NAVEGADOR
                opcoes["user_data_dir"] = str(self.perfil)

                self.context = (
                    self.playwright.chromium.launch_persistent_context(
                        **opcoes
                    )
                )
        else:
            self.context = (
                self.playwright.chromium.launch_persistent_context(**opcoes)
            )

        print(f"[SSW] Perfil: {self.perfil}")

        if self.context.pages:
            self.page = self.context.pages[0]
        else:
            self.page = self.context.new_page()

        self._registrar_observadores_login()

    def _registrar_observadores_login(self):
        """Observa o desafio do AWS WAF e erros de JavaScript no login."""

        def ao_request(request):
            url = (request.url or "").lower()

            if any(termo in url for termo in config.WAF_URLS):
                if not self._waf_visto:
                    self._waf_visto = True
                    print(
                        "[SSW] Desafio AWS WAF detectado "
                        "(HTTP 202); aguardando liberação da página."
                    )

                self._eventos_waf.append(request.url)

        try:
            self.context.on("request", ao_request)
        except Exception:
            pass

        try:
            self.page.on(
                "pageerror",
                lambda erro: self._erros_js.append(str(erro)),
            )
        except Exception:
            pass

    def fechar(self):
        print("[SSW] Fechando navegador...")

        try:
            if self.context:
                self.context.close()
        except Exception:
            pass

        try:
            if self.playwright:
                self.playwright.stop()
        except Exception:
            pass

        self.context = None
        self.page = None
        self.pagina_605 = None
        self.frame_605 = None
        self._pagina_listener = None

    # =========================================================
    # CAPTCHA / INTERVENÇÃO MANUAL
    # =========================================================

    def _menu_ativo(self) -> bool:
        """True quando o menu do SSW já está disponível (sessão ativa)."""

        try:
            return self.page.locator(self.SEL_MENU).first.count() > 0
        except Exception:
            return False

    def _captcha_visivel(self) -> bool:
        """Pista de que há CAPTCHA na tela (usada só para avisar).

        O fim da espera NÃO depende desta função: ela termina quando a
        página esperada (menu ou 605) aparece. Assim funciona mesmo que
        o CAPTCHA seja um componente proprietário, sem texto conhecido.
        """

        try:
            for frame in self.page.frames:
                try:
                    if "captcha" in (frame.url or "").lower():
                        return True

                    for seletor in config.CAPTCHA_SELETORES:
                        if frame.locator(seletor).first.count() > 0:
                            return True

                    corpo = frame.locator("body").first

                    if corpo.count() > 0:
                        texto = normalizar(corpo.inner_text(timeout=1000))
                        if contem_alguma(texto, config.CAPTCHA_TEXTOS):
                            return True

                except Exception:
                    continue

        except Exception:
            pass

        return False

    def _aguardar_humano(
        self, titulo, instrucao, condicao, timeout=None
    ) -> bool:
        """Espera você resolver o CAPTCHA; termina quando ``condicao`` é True."""

        timeout = config.ESPERA_CAPTCHA_SEGUNDOS if timeout is None else timeout
        inicio = time.time()
        avisou = False
        ultimo_aviso = 0.0

        while time.time() - inicio < timeout:
            if self.page is None or self.page.is_closed():
                print("[MANUAL] A janela foi fechada; abortando a espera.")
                return False

            try:
                if condicao():
                    return True
            except Exception:
                pass

            if not avisou:
                print()
                print("=" * 72)
                print(f"[MANUAL] {titulo}")
                print(f"[MANUAL] {instrucao}")
                print(
                    "[MANUAL] A automação detecta sozinha quando a página "
                    "esperada aparece e continua."
                )
                print(f"[MANUAL] Limite de {timeout}s. Ctrl+C cancela.")
                print(
                    "[MANUAL] Se a página estiver branca, pressione F5 "
                    "para recarregar."
                )
                print("=" * 72)

                # Diagnóstico rápido: ajuda a distinguir "página branca de
                # verdade" de "página certa, mas CAPTCHA não renderizou".
                try:
                    print(f"[MANUAL] URL atual: {self.page.url}")
                except Exception:
                    pass

                try:
                    print(
                        f"[MANUAL] Título: {self.page.title()!r} "
                        f"| frames: {len(self.page.frames)}"
                    )
                except Exception:
                    pass

                avisou = True
                ultimo_aviso = time.time()

            elif time.time() - ultimo_aviso >= config.INTERVALO_AVISO_CAPTCHA:
                restante = max(0, int(timeout - (time.time() - inicio)))
                print(
                    f"[MANUAL] Aguardando resolução... {restante}s restantes."
                )
                ultimo_aviso = time.time()

            try:
                self.page.wait_for_timeout(500)
            except Exception:
                if self.page is None or self.page.is_closed():
                    print(
                        "[MANUAL] A janela foi fechada durante a espera; "
                        "abortando."
                    )
                    return False
                raise

        return False

    def _aguardar_login_manual(self) -> bool:
        return self._aguardar_humano(
            "CAPTCHA / LOGIN MANUAL",
            "Resolva o desafio/reCAPTCHA na janela aberta, conclua o "
            "login e clique em entrar se o site pedir.",
            self._menu_ativo,
        )

    def _aguardar_605_manual(self) -> bool:
        def pagina_605_aberta():
            return any(
                self.URL_605 in (pagina.url or "")
                for pagina in self.context.pages
            )

        return self._aguardar_humano(
            "CAPTCHA AO ABRIR A 605",
            "Resolva o desafio na janela aberta; a tela 605 é detectada "
            "automaticamente.",
            pagina_605_aberta,
        )

    # =========================================================
    # LOGIN
    # =========================================================

    def acessar_ssw(self):
        print("[SSW] Acessando SSW...")

        resposta = self.page.goto(
            self.URL_LOGIN,
            wait_until="domcontentloaded",
            timeout=45000,
        )

        if resposta is not None and resposta.status == 202:
            print(
                "[SSW] HTTP 202: o SSW iniciou desafio anti-bot. "
                "Aguardando a liberação da página."
            )

        self.page.wait_for_timeout(1500)
        self._fazer_login()

    def _pagina_login_branca(self) -> bool:
        """True quando a página não tem texto nem HTML relevante."""

        try:
            texto = self.page.evaluate(
                "document.body ? document.body.innerText.trim() : ''"
            )
            tamanho_html = len(self.page.content())
        except Exception:
            return False

        return not texto and tamanho_html < 2000

    def _diagnosticar_pagina_login(self):
        """Grava no log o que o navegador está vendo na tela branca."""

        print()
        print("=" * 72)
        print("[DIAG] LOGIN NÃO LOCALIZADO")
        print("=" * 72)

        try:
            print(f"[DIAG] URL: {self.page.url}")
            print(f"[DIAG] Título: {self.page.title()!r}")
            print(
                "[DIAG] readyState:",
                self.page.evaluate("document.readyState"),
            )
            print(
                "[DIAG] Tamanho do HTML:",
                len(self.page.content()),
            )
            texto = self.page.evaluate(
                "document.body ? document.body.innerText.trim() : ''"
            )
            print(f"[DIAG] Texto do body: {texto[:300]!r}")
        except Exception as erro:
            print(f"[DIAG] Estado da página indisponível: {erro!r}")

        print(f"[DIAG] Frames ({len(self.page.frames)}):")
        for frame in self.page.frames:
            try:
                print(f"[DIAG]   {frame.url}")
            except Exception:
                pass

        print(f"[DIAG] Desafio WAF visto: {self._waf_visto}")
        print(f"[DIAG] Eventos WAF: {len(self._eventos_waf)}")
        print(f"[DIAG] Erros JavaScript: {self._erros_js[:5]}")
        print("=" * 72)
        print()

    def _fazer_login(self):
        print("[SSW] Procurando tela de login...")

        login_frame = None
        prazo = time.time() + config.ESPERA_LOGIN_SEGUNDOS
        intervalo_recarga = max(
            10, config.ESPERA_LOGIN_SEGUNDOS // 3
        )
        proxima_recarga = time.time() + intervalo_recarga
        recargas = 0

        while time.time() < prazo:

            if self.page.is_closed():
                raise RuntimeError(
                    "A janela do navegador foi fechada antes do login."
                )

            for frame in self.page.frames:
                try:
                    usuario = frame.locator('input[name="f3"]')
                    senha = frame.locator('input[name="f4"]')

                    if usuario.count() > 0 and senha.count() > 0:
                        login_frame = frame
                        break

                except Exception:
                    pass

            if login_frame is not None:
                break

            if self._menu_ativo():
                print("[SSW] Sessão já está ativa.")
                return

            # Página branca (WAF ainda resolvendo): recarrega antes
            # de desistir e pedir intervenção manual.
            if (
                time.time() >= proxima_recarga
                and recargas < config.RECARGAS_LOGIN
                and self._pagina_login_branca()
            ):
                recargas += 1
                print(
                    f"[SSW] Página branca detectada; recarregando "
                    f"({recargas}/{config.RECARGAS_LOGIN})..."
                )

                try:
                    self.page.reload(
                        wait_until="domcontentloaded",
                        timeout=30000,
                    )
                except Exception as erro:
                    print(f"[SSW] Falha ao recarregar: {erro!r}")

                proxima_recarga = time.time() + intervalo_recarga

            self.page.wait_for_timeout(300)

        if login_frame is None:
            self._diagnosticar_pagina_login()

            if not self._aguardar_login_manual():
                raise RuntimeError(
                    "Não foi possível localizar a tela de login "
                    "nem detectar o fim do CAPTCHA a tempo."
                )

            return

        print("[SSW] Tela de login encontrada.")
        print("[SSW] Fazendo login...")

        login_frame.locator('input[name="f1"]').first.fill(self.dominio)
        login_frame.locator('input[name="f2"]').first.fill(self.cpf)
        login_frame.locator('input[name="f3"]').first.fill(self.usuario)
        login_frame.locator('input[name="f4"]').first.fill(self.senha)

        botao = login_frame.locator(
            'a[onclick*="ajaxEnvia(\'L\'"]'
        ).first

        botao.wait_for(state="visible", timeout=10000)
        botao.click()

        # -----------------------------------------------------
        # Esperar o menu.
        # -----------------------------------------------------

        prazo = time.time() + 20

        while time.time() < prazo:
            if self._menu_ativo():
                print("[SSW] Login concluído.")
                return

            self.page.wait_for_timeout(300)

        if self._captcha_visivel():
            print("[SSW] CAPTCHA detectado na tela de login.")

        if not self._aguardar_login_manual():
            raise RuntimeError(
                "Login executado, mas o menu não apareceu "
                "mesmo após a espera pelo CAPTCHA."
            )

        print("[SSW] Login concluído.")

    # =========================================================
    # ABRIR 605
    # =========================================================

    def _pagina_605_ativa(self) -> bool:
        if self.pagina_605 is None:
            return False

        try:
            return not self.pagina_605.is_closed()

        except Exception:
            return False

    def _abrir_605(self):
        # Se já temos a 605 aberta, nunca abrir outra.
        if self._pagina_605_ativa():
            return

        print("[SSW] Preparando abertura da opção 605...")

        self.pagina_605 = None
        self.frame_605 = None

        # -----------------------------------------------------
        # A 605 pode já estar aberta (segunda execução, por exemplo).
        # -----------------------------------------------------

        for pagina in self.context.pages:
            try:
                if self.URL_605 in pagina.url:
                    print("[SSW] Tela 605 já estava aberta.")
                    self.pagina_605 = pagina
                    break

            except Exception:
                pass

        # -----------------------------------------------------
        # Se não estiver, enviar 605 UMA ÚNICA VEZ.
        # -----------------------------------------------------

        if self.pagina_605 is None:

            campo_menu = self.page.locator(self.SEL_MENU).first
            campo_menu.wait_for(state="visible", timeout=10000)

            campo_menu.fill("")
            campo_menu.fill("605")

            print("[SSW] Enviando opção 605...")

            # O SSW usa onchange="doOption()".
            campo_menu.evaluate(
                "element => element.dispatchEvent("
                "new Event('change', { bubbles: true }))"
            )

        # -----------------------------------------------------
        # A abertura é assíncrona: observar todas as páginas.
        # Usar wait_for_timeout (não time.sleep) para o Playwright
        # continuar processando os eventos do navegador.
        # -----------------------------------------------------

        print("[SSW] Aguardando a tela 605...")

        prazo = time.time() + 60

        while time.time() < prazo:

            if self.pagina_605 is None:
                for pagina in self.context.pages:
                    try:
                        if self.URL_605 in pagina.url:
                            self.pagina_605 = pagina
                            print("[SSW] Tela 605 encontrada.")
                            print("[SSW] URL:", pagina.url)
                            break

                    except Exception:
                        pass

            if self.pagina_605 is not None:
                break

            self.page.wait_for_timeout(200)

        if self.pagina_605 is None:

            if self._captcha_visivel():
                print("[SSW] CAPTCHA detectado ao abrir a 605.")

            if self._aguardar_605_manual():
                for pagina in self.context.pages:
                    try:
                        if self.URL_605 in pagina.url:
                            self.pagina_605 = pagina
                            print(
                                "[SSW] Tela 605 encontrada após "
                                "resolução manual."
                            )
                            print("[SSW] URL:", pagina.url)
                            break

                    except Exception:
                        pass

            if self.pagina_605 is None:
                print("[SSW] Páginas existentes no momento da falha:")

                for i, pagina in enumerate(self.context.pages):
                    try:
                        print(f"[{i}] {pagina.url}")
                    except Exception:
                        print(f"[{i}] <URL indisponível>")

                raise RuntimeError(
                    "A tela 605 não apareceu dentro de 60 segundos "
                    "nem após a espera pelo CAPTCHA."
                )

        # -----------------------------------------------------
        # Registrar o evento de download ANTES de qualquer coisa
        # que possa falhar: se a localização do frame der erro,
        # a próxima consulta ainda consegue usar esta página.
        # -----------------------------------------------------

        self._registrar_listener_download()

        try:
            self.pagina_605.wait_for_load_state(
                "domcontentloaded",
                timeout=15000,
            )
        except Exception:
            pass

        self._localizar_frame_605()

        print("[SSW] 605 pronta para consultas.")

    def _registrar_listener_download(self):
        if self._pagina_listener is self.pagina_605:
            return

        self.pagina_605.on("download", self._quando_download)
        self._pagina_listener = self.pagina_605

    def _garantir_pagina_605(self):
        if self._pagina_605_ativa():
            return

        if self.pagina_605 is not None:
            print("[SSW] A tela 605 foi fechada; abrindo novamente...")

        self.pagina_605 = None
        self.frame_605 = None
        self._pagina_listener = None

        self._abrir_605()

    # =========================================================
    # FRAME DA 605
    # =========================================================

    def _localizar_frame_605(self):
        print("[SSW 605] Procurando frame com os campos...")

        self.frame_605 = None
        prazo = time.time() + 20

        while time.time() < prazo:

            for frame in self.pagina_605.frames:
                try:
                    campo_edi = frame.locator(self.SEL_EDI)
                    campo_data = frame.locator(self.SEL_DATA)

                    if (
                        campo_edi.count() > 0
                        and campo_data.count() > 0
                    ):
                        self.frame_605 = frame
                        print(
                            "[SSW 605] Frame encontrado:",
                            frame.url,
                        )
                        return

                except Exception:
                    pass

            self.pagina_605.wait_for_timeout(300)

        raise RuntimeError(
            "Não foi possível localizar o frame "
            "com os campos EDI/DATA da 605."
        )

    def _frame_605_tem_campos(self) -> bool:
        if self.frame_605 is None:
            return False

        try:
            return (
                self.frame_605.locator(self.SEL_EDI).count() > 0
                and self.frame_605.locator(self.SEL_DATA).count() > 0
            )

        except Exception:
            return False

    def _garantir_frame_605(self):
        if self.pagina_605 is None or self.pagina_605.is_closed():
            raise RuntimeError("A tela 605 não está aberta.")

        if self._frame_605_tem_campos():
            return

        print("[SSW 605] Relocalizando frame...")
        self.frame_605 = None

        try:
            self._localizar_frame_605()
            return

        except RuntimeError as erro:
            # Uma queda de rede pode deixar a aba numa página de erro
            # do próprio navegador (sem os campos). Recarregar a 605
            # costuma recuperar a tela quando a conexão volta.
            print(
                "[SSW 605] Campos não encontrados; "
                "recarregando a tela 605..."
            )

            try:
                self.pagina_605.reload(
                    wait_until="domcontentloaded",
                    timeout=30000,
                )
            except Exception as erro_reload:
                print(
                    "[SSW 605] Falha ao recarregar a tela 605:",
                    repr(erro_reload),
                )
                raise erro

            self.frame_605 = None
            self._localizar_frame_605()

    # =========================================================
    # PREENCHER E EXECUTAR
    # =========================================================

    def _preencher_605(self, edi: str, data: date):
        self._garantir_frame_605()

        data_ssw = data.strftime("%d%m%y")

        print(
            f"[SSW 605] EDI={edi} | "
            f"DATA={data.strftime('%d/%m/%Y')} | "
            f"SSW={data_ssw}"
        )

        campo_edi = self.frame_605.locator(self.SEL_EDI).first
        campo_data = self.frame_605.locator(self.SEL_DATA).first

        campo_edi.wait_for(state="visible", timeout=10000)
        campo_data.wait_for(state="visible", timeout=10000)

        campo_edi.fill("")
        campo_edi.fill(edi)

        campo_data.fill("")
        campo_data.fill(data_ssw)

        # -----------------------------------------------------
        # Conferência (apenas avisa: o SSW pode formatar o campo).
        # -----------------------------------------------------

        valor_edi = campo_edi.input_value().strip()
        valor_data = campo_data.input_value().strip()

        print("[SSW 605] Campo EDI:", valor_edi)
        print("[SSW 605] Campo DATA:", valor_data)

        if valor_edi != str(edi).strip():
            print(
                "[ATENÇÃO] O campo EDI não ficou com o valor esperado "
                f"({edi!r} -> {valor_edi!r})."
            )

        if normalizar(valor_data).replace("/", "") != data_ssw:
            print(
                "[ATENÇÃO] O campo DATA não ficou com o valor esperado "
                f"({data_ssw} -> {valor_data!r})."
            )

    def _executar(self):
        self._garantir_frame_605()

        print("[SSW 605] Clicando em iniciar...")

        botao = self.frame_605.locator(
            'a[onclick*="ajaxEnvia(\'ENV_EDI\', 1)"]'
        ).first

        if botao.count() == 0:
            botao = self.frame_605.locator(
                'a[onclick*="ENV_EDI"]'
            ).first

        botao.wait_for(state="visible", timeout=10000)

        # Última conferência antes do clique: uma mensagem atrasada da
        # consulta anterior não pode sobrar visível na tela. Não garante
        # o frame aqui para não recarregar a página e perder os campos
        # que acabaram de ser preenchidos.
        if not self._fechar_dialog_existente(garantir_frame=False):
            raise RuntimeError(
                "mensagem anterior ainda visível; consulta cancelada"
            )

        botao.click()

        print("[SSW 605] Processamento iniciado.")

    # =========================================================
    # DOWNLOADS
    # =========================================================

    def _quando_download(self, download):
        """O evento apenas guarda o objeto Download.

        A gravação acontece em _esperar_resultado(), no fluxo
        principal, para não haver corrida com a consulta.
        """

        try:
            nome = download.suggested_filename

            if not nome.lower().endswith(".zip"):
                print("[SSW 605] Download não ZIP ignorado:", nome)
                return

            self.download_pendente = download

            print(
                "[SSW 605] Download detectado, aguardando conclusão:",
                nome,
            )

        except Exception as erro:
            print(
                "[SSW 605] Erro no evento de download:",
                repr(erro),
            )

    def _gerar_nome_unico(self, nome: str) -> Path:
        caminho = self.downloads_dir / nome

        if not caminho.exists():
            return caminho

        contador = 1

        while True:
            novo = caminho.with_name(
                f"{caminho.stem}_{contador}{caminho.suffix}"
            )

            if not novo.exists():
                return novo

            contador += 1

    def _dados_do_arquivo(self, caminho: Path):
        """Descobre EDI e data pelo nome do ZIP.

        O nome traz os dois (ex.: rod_ssw2911_2349_25082026143015.zip),
        então ele é a fonte mais confiável. Se algo não for reconhecido,
        usa os dados da consulta atual como reserva.
        """

        edi = extrair_edi_do_zip(caminho.name) or str(self.edi_atual)
        data = extrair_data_do_zip(caminho.name) or self.data_atual

        return edi, data

    def _registrar_download(self, caminho: Path):
        edi, data = self._dados_do_arquivo(caminho)

        if edi != str(self.edi_atual) or data != self.data_atual:
            print(
                "[ATENÇÃO] O ZIP corresponde a EDI "
                f"{edi} | {data.strftime('%d/%m/%Y')}, mas a consulta "
                f"atual era EDI {self.edi_atual} | "
                f"{self.data_atual.strftime('%d/%m/%Y')}. "
                "O metadata usará os dados do próprio arquivo."
            )

        registro = {
            "edi": edi,
            "data": data.isoformat(),
            "arquivo": caminho.name,
        }

        with self.metadata_file.open("a", encoding="utf-8") as arquivo:
            arquivo.write(
                json.dumps(registro, ensure_ascii=False) + "\n"
            )

        print(
            "[META] Associado:"
            f" EDI {edi} | {data.strftime('%d/%m/%Y')}"
            f" | {caminho.name}"
        )

    def _drenar_download_pendente(self):
        """Salva um download que chegou depois do fim da consulta anterior.

        Sem isso, o objeto Download seria descartado na próxima consulta
        e o arquivo (já baixado) se perderia.
        """

        if self.download_pendente is None:
            return

        download = self.download_pendente
        self.download_pendente = None

        print(
            "[SSW 605] Download atrasado da consulta anterior "
            "detectado; salvando antes de seguir."
        )

        resultado = self._salvar_download(download)

        if resultado is None:
            return

        if resultado.get("status") == "download":
            print(
                "[SSW 605] Download atrasado salvo:",
                Path(resultado["arquivo"]).name,
            )
        else:
            print(
                "[SSW 605] Não foi possível salvar o download atrasado:",
                resultado.get("mensagem"),
            )

    def _salvar_download(self, download):
        try:
            nome = download.suggested_filename

            if not nome.lower().endswith(".zip"):
                print("[SSW 605] Download ignorado (não é ZIP):", nome)
                return None

            caminho = self._gerar_nome_unico(nome)

            print("[SSW 605] Salvando download:", caminho.name)

            download.save_as(str(caminho))

            if not caminho.exists():
                print("[SSW 605] ERRO: arquivo não apareceu após o download.")
                return {
                    "status": "erro_download",
                    "mensagem": "o arquivo não apareceu após o download",
                    "arquivo": None,
                }

            tamanho_mb = caminho.stat().st_size / (1024 * 1024)
            self._registrar_download(caminho)

            print(
                f"[SSW 605] Download concluído: {caminho.name} "
                f"({tamanho_mb:.1f} MB)"
            )

            return {
                "status": "download",
                "mensagem": "",
                "arquivo": str(caminho),
            }

        except Exception as erro:
            print("[SSW 605] Erro ao salvar download:", repr(erro))

            # save_as pode deixar um arquivo parcial quando o download
            # é cancelado no meio. Ele não pode virar "processado".
            try:
                if "caminho" in locals() and caminho.exists():
                    print(
                        "[SSW 605] Removendo arquivo parcial:",
                        caminho.name,
                    )
                    caminho.unlink()
            except Exception:
                pass

            return {
                "status": "erro_download",
                "mensagem": repr(erro),
                "arquivo": None,
            }

    # =========================================================
    # MENSAGENS DA TELA (sem dados / erro)
    # =========================================================

    def _ler_dialogo(self):
        """Retorna (elemento, texto) da mensagem VISÍVEL, ou None.

        Mensagem oculta é resto de DOM de uma consulta anterior. Ela
        nunca pode ser lida como resposta da consulta atual: se fosse
        aceita, um "7. OK" antigo marcaria a próxima data como
        "sem dados" sem o SSW ter respondido.
        """

        self._garantir_frame_605()

        dialogos = self.frame_605.locator(self.SEL_DIALOGO)

        try:
            total = dialogos.count()

        except Exception:
            return None

        for indice in range(total):

            dialogo = dialogos.nth(indice)

            try:
                if not dialogo.is_visible():
                    continue

                texto = dialogo.inner_text().strip()

            except Exception:
                continue

            if texto:
                return dialogo, texto

        return None

    def _fechar_dialogo(self, dialogo):
        try:
            dialogo.click()
            return
        except Exception:
            pass

        try:
            dialogo.evaluate("element => element.click()")
        except Exception:
            pass

    def _tratar_dialogo(self, dialogo, texto):
        texto_limpo = " ".join(texto.split())
        normalizado = normalizar(texto_limpo)

        print(f"[SSW 605] Mensagem exibida: {texto_limpo!r}")

        # -----------------------------------------------------
        # Mensagem de erro NÃO pode ser confundida com
        # "sem dados", senão a data seria marcada como
        # processada para sempre.
        # -----------------------------------------------------

        if contem_alguma(normalizado, config.PALAVRAS_ERRO):

            self._fechar_dialogo(dialogo)

            print("[SSW 605] Mensagem tratada como ERRO.")

            return {
                "status": "erro_dialogo",
                "mensagem": texto_limpo,
                "arquivo": None,
            }

        if not mensagem_sem_dados(texto_limpo):
            self._fechar_dialogo(dialogo)
            print(
                "[SSW 605] Mensagem não é uma ausência confirmada. "
                "Consulta mantida pendente."
            )
            return {
                "status": "erro_dialogo",
                "mensagem": texto_limpo,
                "arquivo": None,
            }

        self._fechar_dialogo(dialogo)

        print(
            f"[SSW 605] SEM DADOS: EDI {self.edi_atual} | "
            f"DATA {self.data_atual.strftime('%d/%m/%Y')}"
        )

        return {
            "status": "sem_dados",
            "mensagem": texto_limpo,
            "arquivo": None,
        }

    def _fechar_dialog_existente(self, garantir_frame=True) -> bool:
        """Fecha mensagens visíveis deixadas pela consulta anterior.

        Retorna False quando não conseguiu. Nesse caso a consulta não
        pode prosseguir: a mensagem antiga seria lida como resposta da
        consulta atual.
        """

        if garantir_frame:
            self._garantir_frame_605()

        # Poucas tentativas: se o clique não fechar, é melhor adiar a
        # consulta do que ficar clicando repetidamente na mesma tela.
        for _ in range(6):

            try:
                dialogos = self.frame_605.locator(self.SEL_DIALOGO)
                total = dialogos.count()

            except Exception as erro:
                print(
                    "[SSW 605] Não foi possível fechar a mensagem anterior:",
                    repr(erro),
                )
                return False

            fechou_algum = False

            for indice in range(total):

                dialogo = dialogos.nth(indice)

                try:
                    # Mensagem oculta é resto de DOM e _ler_dialogo a
                    # ignora; não há por que clicar nela.
                    if not dialogo.is_visible():
                        continue

                    texto = dialogo.inner_text().strip()

                except Exception:
                    continue

                if not texto:
                    continue

                print(
                    "[SSW 605] Fechando mensagem anterior:",
                    " ".join(texto.split()),
                )

                self._fechar_dialogo(dialogo)
                fechou_algum = True

            if not fechou_algum:
                return True

            self.pagina_605.wait_for_timeout(300)

        print(
            "[SSW 605] Mensagem anterior continua visível; "
            "consulta adiada para não usar resposta antiga."
        )

        return False

    # =========================================================
    # ESPERAR RESULTADO
    # =========================================================

    def _esperar_resultado(self, timeout=None):
        timeout = self.timeout_resultado if timeout is None else timeout
        inicio = time.time()
        spinner = Spinner("[SSW 605] Aguardando resultado ")

        while time.time() - inicio < timeout:

            # 1. A tela continua aberta?
            if not self._pagina_605_ativa():
                spinner.finalizar()
                print("[SSW 605] A tela 605 foi fechada durante a consulta.")

                return {
                    "status": "pagina_fechada",
                    "mensagem": "a tela 605 foi fechada",
                    "arquivo": None,
                }

            # 2. Download real da consulta atual.
            if self.download_pendente is not None:
                spinner.finalizar()

                download = self.download_pendente
                self.download_pendente = None

                resultado = self._salvar_download(download)

                if resultado is not None:

                    # Um ZIP atrasado de outra consulta foi salvo e
                    # registrado com os dados do próprio nome; este não
                    # é o resultado que estamos esperando.
                    if resultado.get("status") == "download":
                        arquivo = Path(resultado["arquivo"])
                        edi_zip, data_zip = self._dados_do_arquivo(arquivo)

                        if (
                            edi_zip != str(self.edi_atual)
                            or data_zip != self.data_atual
                        ):
                            print(
                                "[SSW 605] Download salvo, mas pertence a "
                                f"EDI {edi_zip} | "
                                f"{data_zip.strftime('%d/%m/%Y')}; "
                                "continuando a esperar a consulta atual."
                            )
                            spinner = Spinner(
                                "[SSW 605] Aguardando resultado "
                            )
                            continue

                    return resultado

            # 3. Mensagem de "sem dados" ou de erro.
            # A busca pode imprimir avisos; limpa a linha antes.
            spinner.limpar()
            dialogo = self._ler_dialogo()

            if dialogo is not None:
                return self._tratar_dialogo(*dialogo)

            # 4. Pequena espera permitindo eventos do Playwright.
            spinner.atualizar()
            self.pagina_605.wait_for_timeout(300)

        spinner.finalizar()

        print(
            "[SSW 605] TIMEOUT:"
            f" EDI {self.edi_atual}"
            f" | {self.data_atual.strftime('%d/%m/%Y')}"
        )

        return {
            "status": "timeout",
            "mensagem": f"sem resposta em {timeout}s",
            "arquivo": None,
        }

    # =========================================================
    # CONSULTA DE UM DIA
    # =========================================================

    def gerar_dia(self, edi: str, data: date, timeout=None) -> dict:
        # Antes de mexer em qualquer coisa, resolve um download que
        # tenha chegado atrasado da consulta anterior.
        try:
            self._drenar_download_pendente()
        except Exception as erro:
            print(
                "[SSW 605] Falha ao salvar download atrasado:",
                repr(erro),
            )

        self._garantir_pagina_605()
        self._garantir_frame_605()

        # Fechar mensagem antiga. Se ela não fechar, esta consulta fica
        # pendente: ler a mensagem anterior seria pior que repetir.
        if not self._fechar_dialog_existente():
            return {
                "status": "erro_dialogo",
                "mensagem": "a mensagem anterior não pôde ser fechada",
                "arquivo": None,
            }

        # Associar EDI + DATA antes do clique.
        self.edi_atual = str(edi)
        self.data_atual = data
        self.download_pendente = None

        self._preencher_605(edi, data)
        self._executar()

        print("[SSW 605] Aguardando resultado...")

        return self._esperar_resultado(timeout)
