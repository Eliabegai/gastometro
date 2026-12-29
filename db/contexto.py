"""Espaço ativo: de quem são os dados que o código está lendo/gravando agora.

Cada espaço (uma casa/conta de usuário) tem o próprio banco SQLite, PDFs,
backups e preferências. Nada é compartilhado entre espaços.

- O espaço **principal** (`legado=True`) usa os caminhos de antes: banco em
  `GASTOMETRO_DB_URL`/`<dados>/gastometro.db`, PDFs em `<raiz>/entrada/`.
  É onde ficam os dados que já existiam antes da separação por espaço.
- Os demais ficam em `<dados>/espacos/<slug>/` (banco, `entrada/`, `saida/`,
  `backups/`).

Como o espaço é escolhido (primeiro que existir):

1. `usar_espaco(...)` — override explícito (CLI, aceite de convite, testes);
2. no Streamlit, o espaço da sessão, gravado por `app.auth.exigir_acesso`;
3. sem nenhum dos dois: o principal (`None`) — CLI, scripts e dev sem login.

Com login ligado, uma sessão do Streamlit sem espaço **não** cai no
principal: `espaco_atual()` levanta `SemEspacoError` (falha fechada), para
que um bug de fluxo nunca mostre os dados do principal a outra pessoa.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
CHAVE_SESSAO = "_gm_espaco"


class SemEspacoError(PermissionError):
    """Sessão autenticada sem espaço definido: acesso a dados bloqueado."""


def dir_dados_base() -> Path:
    """Pasta raiz dos dados (`GASTOMETRO_DADOS_DIR` ou `<raiz>/dados`)."""
    override = os.getenv("GASTOMETRO_DADOS_DIR")
    base = Path(override).expanduser().resolve() if override else RAIZ / "dados"
    base.mkdir(parents=True, exist_ok=True)
    return base


@dataclass(frozen=True)
class Espaco:
    id: int
    slug: str
    nome: str
    legado: bool = False

    @property
    def pasta(self) -> Path:
        if self.legado:
            return dir_dados_base()
        return dir_dados_base() / "espacos" / self.slug

    @property
    def url(self) -> str:
        if self.legado:
            explicita = os.getenv("GASTOMETRO_DB_URL")
            if explicita:
                return explicita
        return f"sqlite:///{self.pasta / 'gastometro.db'}"

    @property
    def entrada(self) -> Path:
        return RAIZ / "entrada" if self.legado else self.pasta / "entrada"

    @property
    def saida(self) -> Path:
        return RAIZ / "saida" if self.legado else self.pasta / "saida"


_override: ContextVar[Espaco | None] = ContextVar("gm_espaco_override", default=None)


def _auth_habilitada() -> bool:
    return os.getenv("GASTOMETRO_AUTH_ENABLED", "false").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _sessao_streamlit() -> tuple[bool, Espaco | None]:
    """(está numa sessão do Streamlit?, espaço gravado na sessão)."""
    try:
        from streamlit.runtime.scriptrunner import get_script_run_ctx
    except ImportError:  # pragma: no cover - streamlit é dependência
        return False, None
    ctx = get_script_run_ctx(suppress_warning=True)
    if ctx is None:
        return False, None
    # O session_state interno (SafeSessionState) não tem `.get`.
    valor = ctx.session_state[CHAVE_SESSAO] if CHAVE_SESSAO in ctx.session_state else None  # noqa: SIM401
    return True, valor if isinstance(valor, Espaco) else None


def espaco_atual() -> Espaco | None:
    """Espaço ativo, ou `None` para o principal (sem separação)."""
    explicito = _override.get()
    if explicito is not None:
        return explicito
    em_sessao, da_sessao = _sessao_streamlit()
    if da_sessao is not None:
        return da_sessao
    if em_sessao and _auth_habilitada():
        raise SemEspacoError("Sessão sem espaço definido. Entre novamente.")
    return None


def principal_ou_atual() -> Espaco | None:
    """Como `espaco_atual`, mas `None` também quando o ativo é o principal."""
    e = espaco_atual()
    return None if e is None or e.legado else e


@contextmanager
def usar_espaco(espaco: Espaco | None) -> Iterator[None]:
    """Força o espaço dentro do bloco (CLI, aceite de convite, testes)."""
    token = _override.set(espaco)
    try:
        yield
    finally:
        _override.reset(token)


def definir_espaco_da_sessao(espaco: Espaco | None) -> None:
    """Grava (ou limpa) o espaço na sessão atual do Streamlit."""
    import streamlit as st

    if espaco is None:
        st.session_state.pop(CHAVE_SESSAO, None)
    else:
        st.session_state[CHAVE_SESSAO] = espaco


def chave_espaco() -> str:
    """Identificador estável do espaço ativo (para chaves de cache)."""
    e = espaco_atual()
    return "principal" if e is None or e.legado else e.slug


def pasta_dados() -> Path:
    e = espaco_atual()
    pasta = dir_dados_base() if e is None else e.pasta
    pasta.mkdir(parents=True, exist_ok=True)
    return pasta


def pasta_entrada() -> Path:
    e = espaco_atual()
    return RAIZ / "entrada" if e is None else e.entrada


def pasta_saida() -> Path:
    e = espaco_atual()
    return RAIZ / "saida" if e is None else e.saida
