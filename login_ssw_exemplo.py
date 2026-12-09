"""Exemplo independente do fluxo de login do SSW (opção 605).

Serve para enviar a outra pessoa. Não contém credenciais: elas vêm do
.env. Não resolve CAPTCHA: se aparecer desafio, abre o navegador e espera
a resolução manual.

Instalação:
    pip install playwright python-dotenv
    python -m playwright install chromium   # só se NAVEGADOR = None

Configuração: crie um .env ao lado deste arquivo:
    SSW_DOMINIO=...
    SSW_CPF=...
    SSW_USUARIO=...
    SSW_SENHA=...

Executar:
    python login_ssw_exemplo.py
"""

import os
import sys
import time
import unicodedata
from pathlib import Path

from dotenv import load_dotenv
from playwright.sync_api import sync_playwright

# =========================================================
# CONFIGURAÇÃO - ajuste aqui se o SSW mudar
# =========================================================

BASE_DIR = Path(__file__).resolve().parent

LOGIN_URL = "https://tms.ssw.inf.br/bin/ssw0422"

# None = Chromium do Playwright | "chrome" | "msedge"
NAVEGADOR = "chrome"
ARGS_NAVEGADOR = ("--disable-gpu",)
PERFIL = BASE_DIR / ".chrome_ssw_login_exemplo"

# Campos da tela de login do SSW
SEL_DOMINIO = 'input[name="f1"]'
SEL_CPF = 'input[name="f2"]'
SEL_USUARIO = 'input[name="f3"]'
SEL_SENHA = 'input[name="f4"]'
SEL_BOTAO_ENTRAR = 'a[onclick*="ajaxEnvia(\'L\'"]'

# Campo do menu (só aparece quando a sessão está ativa)
SEL_MENU = 'input[name="f3"][maxlength="3"]'

# Tempos
ESPERA_LOGIN_SEGUNDOS = 60      # WAF pode deixar a página branca
RECARGAS_LOGIN = 2              # recarrega se detectar tela branca
ESPERA_CAPTCHA_SEGUNDOS = 900   # 15 min para resolver manualmente
INTERVALO_AVISO_CAPTCHA = 30
SLOW_MO = 200

# Pistas para avisar que pode haver CAPTCHA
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

# O SSW usa AWS WAF: HTTP 202 + challenge.js enquanto a página libera
WAF_URLS = ("awswaf.com", "challenge.js", "mp_verify")


# =========================================================
# AUXILIARES
# =========================================================

def normalizar(texto):
    """Maiúsculas, sem acento e espaços simples."""
    sem_acento = "".join(
        caractere
        for caractere in unicodedata.normalize("NFD", texto)
        if unicodedata.category(caractere) != "Mn"
    )
    return " ".join(sem_acento.upper().split())


# =========================================================
# CLASSE DE LOGIN
# =========================================================

class SSWLogin:
    def __init__(self):
        load_dotenv(BASE_DIR / ".env")

        self.dominio = os.getenv("SSW_DOMINIO")
        self.cpf = os.getenv("SSW_CPF")
        self.usuario = os.getenv("SSW_USUARIO")
        self.senha = os.getenv("SSW_SENHA")

        if not all([self.dominio, self.cpf, self.usuario, self.senha]):
            raise RuntimeError(
                "Credenciais não encontradas no .env "
                f"({BASE_DIR / '.env'})."
            )

        self.perfil = PERFIL
        if NAVEGADOR:
            self.perfil = self.perfil.with_name(
                f"{self.perfil.name}_{NAVEGADOR}"
            )

        self.playwright = None
        self.context = None
        self.page = None

        self._waf_visto = False
        self._eventos_waf = []
        self._erros_js = []

    # -----------------------------------------------------
    # NAVEGADOR
    # -----------------------------------------------------

    def abrir(self):
        print("[LOGIN] Abrindo navegador...")
        self.playwright = sync_playwright().start()

        opcoes = {
            "user_data_dir": str(self.perfil),
            "headless": False,
            "accept_downloads": True,
            "slow_mo": SLOW_MO,
            "args": list(ARGS_NAVEGADOR),
        }

        if NAVEGADOR:
            try:
                self.context = (
                    self.playwright.chromium.launch_persistent_context(
                        channel=NAVEGADOR, **opcoes
                    )
                )
            except Exception as erro:
                print(f"[LOGIN] Falha ao abrir {NAVEGADOR!r}: {erro!r}")
                print("[LOGIN] Tentando Chromium bundled...")

                # O perfil criado pelo Chrome/Edge não é reaproveitado
                # pelo Chromium bundled (isso pode causar tela branca).
                opcoes["user_data_dir"] = str(PERFIL)
                self.context = (
                    self.playwright.chromium.launch_persistent_context(
                        **opcoes
                    )
                )
        else:
            self.context = (
                self.playwright.chromium.launch_persistent_context(**opcoes)
            )

        if self.context.pages:
            self.page = self.context.pages[0]
        else:
            self.page = self.context.new_page()

        self._registrar_observadores()
        print(f"[LOGIN] Perfil: {self.perfil}")

    def fechar(self):
        print("[LOGIN] Fechando navegador...")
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

    def _registrar_observadores(self):
        def ao_request(request):
            url = (request.url or "").lower()
            if any(termo in url for termo in WAF_URLS):
                if not self._waf_visto:
                    self._waf_visto = True
                    print(
                        "[LOGIN] Desafio AWS WAF detectado; "
                        "aguardando liberação da página."
                    )
                self._eventos_waf.append(request.url)

        try:
            self.context.on("request", ao_request)
            self.page.on(
                "pageerror", lambda erro: self._erros_js.append(str(erro))
            )
        except Exception:
            pass

    # -----------------------------------------------------
    # DETECÇÃO
    # -----------------------------------------------------

    def _menu_ativo(self):
        try:
            return self.page.locator(SEL_MENU).first.count() > 0
        except Exception:
            return False

    def _captcha_visivel(self):
        try:
            for frame in self.page.frames:
                try:
                    if "captcha" in (frame.url or "").lower():
                        return True

                    for seletor in CAPTCHA_SELETORES:
                        if frame.locator(seletor).first.count() > 0:
                            return True

                    corpo = frame.locator("body").first
                    if corpo.count() > 0:
                        texto = normalizar(corpo.inner_text(timeout=1000))
                        if any(palavra in texto for palavra in CAPTCHA_TEXTOS):
                            return True
                except Exception:
                    continue
        except Exception:
            pass
        return False

    def _pagina_branca(self):
        try:
            texto = self.page.evaluate(
                "document.body ? document.body.innerText.trim() : ''"
            )
            tamanho_html = len(self.page.content())
        except Exception:
            return False
        return not texto and tamanho_html < 2000

    def _diagnosticar(self):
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
            print("[DIAG] HTML:", len(self.page.content()), "caracteres")
            texto = self.page.evaluate(
                "document.body ? document.body.innerText.trim() : ''"
            )
            print(f"[DIAG] Body: {texto[:300]!r}")
        except Exception as erro:
            print(f"[DIAG] Estado indisponível: {erro!r}")

        print(f"[DIAG] Frames ({len(self.page.frames)}):")
        for frame in self.page.frames:
            try:
                print(f"[DIAG]   {frame.url}")
            except Exception:
                pass

        print(f"[DIAG] WAF visto: {self._waf_visto}")
        print(f"[DIAG] Eventos WAF: {len(self._eventos_waf)}")
        print(f"[DIAG] Erros JS: {self._erros_js[:5]}")
        print("=" * 72)
        print()

    def _aguardar_humano(self):
        """Espera o login manual; termina quando o menu aparece."""

        inicio = time.time()
        avisou = False
        ultimo_aviso = 0.0

        while time.time() - inicio < ESPERA_CAPTCHA_SEGUNDOS:
            if self.page is None or self.page.is_closed():
                print("[MANUAL] Janela fechada; abortando.")
                return False

            try:
                if self._menu_ativo():
                    return True
            except Exception:
                pass

            if not avisou:
                print()
                print("=" * 72)
                print("[MANUAL] CAPTCHA / LOGIN MANUAL")
                print(
                    "[MANUAL] Resolva o desafio na janela e conclua o "
                    "login. Se a página estiver branca, pressione F5."
                )
                print(
                    "[MANUAL] A automação detecta o menu sozinha e "
                    "continua. Ctrl+C cancela."
                )
                print("=" * 72)
                avisou = True
                ultimo_aviso = time.time()
            elif time.time() - ultimo_aviso >= INTERVALO_AVISO_CAPTCHA:
                restante = max(
                    0, int(ESPERA_CAPTCHA_SEGUNDOS - (time.time() - inicio))
                )
                print(f"[MANUAL] Aguardando... {restante}s restantes.")
                ultimo_aviso = time.time()

            try:
                self.page.wait_for_timeout(500)
            except Exception:
                if self.page is None or self.page.is_closed():
                    print("[MANUAL] Janela fechada; abortando.")
                    return False
                raise

        return False

    # -----------------------------------------------------
    # FLUXO PRINCIPAL
    # -----------------------------------------------------

    def acessar(self):
        print("[LOGIN] Acessando SSW...")
        resposta = self.page.goto(
            LOGIN_URL,
            wait_until="domcontentloaded",
            timeout=45000,
        )
        if resposta is not None and resposta.status == 202:
            print("[LOGIN] HTTP 202: desafio anti-bot em andamento.")

        self.page.wait_for_timeout(1500)
        login_frame = None

        prazo = time.time() + ESPERA_LOGIN_SEGUNDOS
        intervalo = max(10, ESPERA_LOGIN_SEGUNDOS // 3)
        proxima_recarga = time.time() + intervalo
        recargas = 0

        while time.time() < prazo:
            if self.page.is_closed():
                raise RuntimeError("Janela fechada antes do login.")

            for frame in self.page.frames:
                try:
                    if (
                        frame.locator(SEL_USUARIO).count() > 0
                        and frame.locator(SEL_SENHA).count() > 0
                    ):
                        login_frame = frame
                        break
                except Exception:
                    pass

            if login_frame is not None:
                break

            if self._menu_ativo():
                print("[LOGIN] Sessão já estava ativa.")
                return True

            if (
                time.time() >= proxima_recarga
                and recargas < RECARGAS_LOGIN
                and self._pagina_branca()
            ):
                recargas += 1
                print(f"[LOGIN] Página branca; recarregando ({recargas})...")
                try:
                    self.page.reload(
                        wait_until="domcontentloaded", timeout=30000
                    )
                except Exception as erro:
                    print(f"[LOGIN] Falha ao recarregar: {erro!r}")
                proxima_recarga = time.time() + intervalo

            self.page.wait_for_timeout(300)

        if login_frame is None:
            self._diagnosticar()
            if not self._aguardar_humano():
                raise RuntimeError(
                    "Não foi possível localizar a tela de login "
                    "nem detectar o fim do CAPTCHA."
                )
            print("[LOGIN] Login concluído manualmente.")
            return True

        print("[LOGIN] Tela de login encontrada. Preenchendo...")
        login_frame.locator(SEL_DOMINIO).first.fill(self.dominio)
        login_frame.locator(SEL_CPF).first.fill(self.cpf)
        login_frame.locator(SEL_USUARIO).first.fill(self.usuario)
        login_frame.locator(SEL_SENHA).first.fill(self.senha)

        botao = login_frame.locator(SEL_BOTAO_ENTRAR).first
        botao.wait_for(state="visible", timeout=10000)
        botao.click()

        prazo = time.time() + 20
        while time.time() < prazo:
            if self._menu_ativo():
                print("[LOGIN] Login concluído. Menu disponível.")
                return True
            self.page.wait_for_timeout(300)

        if self._captcha_visivel():
            print("[LOGIN] CAPTCHA detectado após o clique.")

        if not self._aguardar_humano():
            raise RuntimeError(
                "Login enviado, mas o menu não apareceu a tempo."
            )

        print("[LOGIN] Login concluído manualmente.")
        return True


# =========================================================
# EXEMPLO DE USO
# =========================================================

if __name__ == "__main__":
    for fluxo in (sys.stdout, sys.stderr):
        try:
            fluxo.reconfigure(errors="replace")
        except Exception:
            pass

    login = SSWLogin()
    try:
        login.abrir()
        login.acessar()
    finally:
        login.fechar()
