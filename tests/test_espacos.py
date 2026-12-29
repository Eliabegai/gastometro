"""Separação por espaço: convites, isolamento de dados e falha fechada."""

from __future__ import annotations

from pathlib import Path

import pytest

from db import espacos
from db.contexto import (
    CHAVE_SESSAO,
    SemEspacoError,
    chave_espaco,
    espaco_atual,
    pasta_entrada,
    usar_espaco,
)


@pytest.fixture
def controle(banco_temporario, monkeypatch):
    """Banco principal de teste + controle.db no mesmo diretório temporário."""
    monkeypatch.setenv("GASTOMETRO_ALLOWED_EMAILS", "Eu@Gmail.com, ana@gmail.com")
    monkeypatch.delenv("GASTOMETRO_ADMIN_EMAILS", raising=False)
    return banco_temporario


def _dividas() -> list[str]:
    from db.repository import listar_dividas_df

    df = listar_dividas_df(incluir_quitadas=True)
    return sorted(df["nome"]) if not df.empty else []


def test_allowlist_vira_donos_do_principal(controle):
    m = espacos.membro_do_email("eu@gmail.com")
    assert m is not None and m.espaco.legado and m.papel == espacos.PAPEL_DONO
    assert espacos.membro_do_email("ANA@gmail.com") is not None
    assert espacos.membro_do_email("estranho@gmail.com") is None
    assert espacos.eh_admin("eu@gmail.com")
    assert not espacos.eh_admin("estranho@gmail.com")


def test_admin_explicito_por_variavel(controle, monkeypatch):
    monkeypatch.setenv("GASTOMETRO_ADMIN_EMAILS", "eu@gmail.com")
    assert espacos.eh_admin("eu@gmail.com")
    assert not espacos.eh_admin("ana@gmail.com")


def test_convite_para_espaco_novo_isola_os_dados(controle):
    from db.repository import salvar_divida

    salvar_divida(nome="Casa do principal", saldo=1000, parcela_mensal=100)

    espacos.convidar(
        "maria@gmail.com", convidado_por="eu@gmail.com", nome_novo_espaco="Casa da Maria"
    )
    assert espacos.membro_do_email("maria@gmail.com") is None
    m = espacos.aceitar_convite("maria@gmail.com")
    assert m.papel == espacos.PAPEL_DONO and not m.espaco.legado
    assert espacos.convite_do_email("maria@gmail.com") is None

    with usar_espaco(m.espaco):
        assert _dividas() == []  # não vê nada do principal
        salvar_divida(nome="Carro da Maria", saldo=500, parcela_mensal=50)
        assert _dividas() == ["Carro da Maria"]
        assert pasta_entrada() == m.espaco.pasta / "entrada"
        assert chave_espaco() == m.espaco.slug
        from sqlmodel import select

        from db.engine import get_session
        from db.models import Pessoa

        with get_session() as s:
            assert s.exec(select(Pessoa)).all() == []  # sem nomes do principal

    assert _dividas() == ["Casa do principal"]  # principal intacto
    assert Path(m.espaco.url.removeprefix("sqlite:///")).exists()


def test_convite_para_espaco_existente(controle):
    principal = espacos.espaco_principal()
    espacos.convidar(
        "filho@gmail.com", convidado_por="eu@gmail.com", espaco_id=principal.id
    )
    m = espacos.aceitar_convite("filho@gmail.com")
    assert m.espaco == principal and m.papel == espacos.PAPEL_MEMBRO


def test_convite_valida_entrada(controle):
    with pytest.raises(espacos.EspacoError, match="inválido"):
        espacos.convidar("sem-arroba", convidado_por="eu", nome_novo_espaco="X")
    with pytest.raises(espacos.EspacoError, match="já tem acesso"):
        espacos.convidar("eu@gmail.com", convidado_por="eu", nome_novo_espaco="X")
    with pytest.raises(espacos.EspacoError, match="Escolha"):
        espacos.convidar("x@gmail.com", convidado_por="eu")
    with pytest.raises(espacos.EspacoError, match="Convite não encontrado"):
        espacos.aceitar_convite("ninguem@gmail.com")


def test_slugs_unicos_e_seguros(controle):
    for email in ("a@x.com", "b@x.com"):
        espacos.convidar(email, convidado_por="eu", nome_novo_espaco="Família São João/../")
    a = espacos.aceitar_convite("a@x.com").espaco
    b = espacos.aceitar_convite("b@x.com").espaco
    assert a.slug == "familia-sao-joao"
    assert b.slug == "familia-sao-joao-2"
    assert "/" not in a.slug and ".." not in a.slug


def test_remover_membro_protege_ultimo_dono_e_allowlist(controle):
    with pytest.raises(espacos.EspacoError, match="ALLOWED_EMAILS"):
        espacos.remover_membro("ana@gmail.com")
    espacos.convidar("maria@gmail.com", convidado_por="eu", nome_novo_espaco="Maria")
    espacos.aceitar_convite("maria@gmail.com")
    espacos.remover_membro("maria@gmail.com")
    assert espacos.membro_do_email("maria@gmail.com") is None


def test_migrar_todos_prepara_cada_espaco(controle):
    espacos.convidar("maria@gmail.com", convidado_por="eu", nome_novo_espaco="Maria")
    m = espacos.aceitar_convite("maria@gmail.com")
    Path(m.espaco.url.removeprefix("sqlite:///")).unlink()
    from db.engine import resetar_engine_cache

    resetar_engine_cache()
    slugs = {e.slug for e in espacos.migrar_todos()}
    assert {"principal", m.espaco.slug} <= slugs
    assert Path(m.espaco.url.removeprefix("sqlite:///")).exists()


class _CtxFalso:
    def __init__(self, estado: dict):
        self.session_state = estado


def test_sessao_sem_espaco_com_login_falha_fechada(monkeypatch):
    import streamlit.runtime.scriptrunner as sr

    monkeypatch.setattr(sr, "get_script_run_ctx", lambda suppress_warning=False: _CtxFalso({}))
    monkeypatch.setenv("GASTOMETRO_AUTH_ENABLED", "true")
    with pytest.raises(SemEspacoError):
        espaco_atual()
    from db.engine import url_padrao

    with pytest.raises(SemEspacoError):
        url_padrao()
    monkeypatch.setenv("GASTOMETRO_AUTH_ENABLED", "false")
    assert espaco_atual() is None  # dev sem login: principal


def test_sessao_usa_o_espaco_gravado(monkeypatch):
    import streamlit.runtime.scriptrunner as sr

    e = espacos.Espaco(id=9, slug="maria", nome="Maria")
    monkeypatch.setattr(
        sr, "get_script_run_ctx", lambda suppress_warning=False: _CtxFalso({CHAVE_SESSAO: e})
    )
    monkeypatch.setenv("GASTOMETRO_AUTH_ENABLED", "true")
    assert espaco_atual() == e
    outro = espacos.Espaco(id=10, slug="outro", nome="Outro")
    with usar_espaco(outro):
        assert espaco_atual() == outro  # override explícito vence


def test_cache_por_espaco_nao_mistura(controle):
    import streamlit as st

    from app.helpers import cache_por_espaco

    chamadas: list[str] = []

    @cache_por_espaco(ttl=60, show_spinner=False)
    def quem() -> str:
        chamadas.append(chave_espaco())
        return chave_espaco()

    st.cache_data.clear()
    espacos.convidar("maria@gmail.com", convidado_por="eu", nome_novo_espaco="Maria")
    maria = espacos.aceitar_convite("maria@gmail.com").espaco
    assert quem() == "principal"
    with usar_espaco(maria):
        assert quem() == maria.slug
    assert quem() == "principal"
    assert chamadas == ["principal", maria.slug]  # 3ª chamada veio do cache certo


# --------------------------------------------------------------------------
# Fluxo completo no app, com um usuário Google simulado
# --------------------------------------------------------------------------

_SCRIPT_LOGADO = '''
import runpy
import streamlit as st


class _Usuario(dict):
    is_logged_in = True

    def __getattr__(self, nome):
        return self.get(nome)


st.user = _Usuario(email={email!r}, name="Teste")
runpy.run_path({app!r}, run_name="__main__")
'''


def _app_logado(tmp_path: Path, email: str):
    from streamlit.testing.v1 import AppTest

    raiz = Path(__file__).resolve().parents[1]
    script = tmp_path / f"logado_{email.split('@')[0]}.py"
    script.write_text(
        _SCRIPT_LOGADO.format(email=email, app=str(raiz / "app" / "streamlit_app.py"))
    )
    return AppTest.from_file(str(script), default_timeout=60)


@pytest.fixture
def com_login(controle, monkeypatch):
    import streamlit as st

    monkeypatch.setenv("GASTOMETRO_AUTH_ENABLED", "true")
    original = st.user
    st.cache_data.clear()
    yield
    st.user = original
    st.cache_data.clear()


def _textos(at) -> str:
    partes = [m.value for m in at.markdown] + [e.value for e in at.error]
    partes += [c.value for c in at.caption] + [t.value for t in at.title]
    return "\n".join(str(p) for p in partes)


def test_login_de_membro_entra_no_principal(com_login, tmp_path):
    at = _app_logado(tmp_path, "eu@gmail.com")
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    espaco = at.session_state[CHAVE_SESSAO]
    assert espaco.legado
    assert "Espaço: Principal" in _textos(at)


def test_login_sem_acesso_e_negado(com_login, tmp_path):
    at = _app_logado(tmp_path, "estranho@gmail.com")
    at.run()
    assert not at.exception
    assert "Acesso negado" in _textos(at)
    assert CHAVE_SESSAO not in at.session_state


def test_convidado_aceita_e_ve_so_o_proprio_espaco(com_login, tmp_path):
    from db.repository import salvar_divida

    salvar_divida(nome="Divida do principal", saldo=1000, parcela_mensal=100)
    espacos.convidar("maria@gmail.com", convidado_por="eu@gmail.com", nome_novo_espaco="Maria")

    at = _app_logado(tmp_path, "maria@gmail.com")
    at.run()
    assert "convidou você para criar o espaço" in _textos(at)
    assert CHAVE_SESSAO not in at.session_state
    next(b for b in at.button if b.label == "Aceitar convite").click().run()
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    espaco = at.session_state[CHAVE_SESSAO]
    assert not espaco.legado and espaco.nome == "Maria"

    from streamlit.testing.v1 import AppTest

    raiz = Path(__file__).resolve().parents[1]
    pagina = AppTest.from_file(str(raiz / "app/paginas/dividas.py"), default_timeout=60)
    pagina.session_state[CHAVE_SESSAO] = espaco
    pagina.run()
    assert not pagina.exception, [e.value for e in pagina.exception]
    assert any("Nenhuma dívida" in i.value for i in pagina.info)

    principal = AppTest.from_file(str(raiz / "app/paginas/dividas.py"), default_timeout=60)
    principal.session_state[CHAVE_SESSAO] = espacos.espaco_principal()
    principal.run()
    assert not any("Nenhuma dívida" in i.value for i in principal.info)


def test_pagina_sem_espaco_na_sessao_nao_mostra_dados(com_login):
    from streamlit.testing.v1 import AppTest

    raiz = Path(__file__).resolve().parents[1]
    pagina = AppTest.from_file(str(raiz / "app/paginas/dividas.py"), default_timeout=60)
    pagina.run()
    assert pagina.exception
    assert "sem espaço" in pagina.exception[0].value.lower()


def test_pagina_usuarios_mostra_so_campos_do_destino(controle):
    from streamlit.testing.v1 import AppTest

    raiz = Path(__file__).resolve().parents[1]
    at = AppTest.from_file(str(raiz / "app/paginas/usuarios.py"), default_timeout=60)
    at.run()
    assert not at.exception
    rotulos = [w.label for w in at.text_input]
    assert "Nome do espaço novo" in rotulos
    assert "Espaço" not in [w.label for w in at.selectbox]

    next(w for w in at.text_input if w.label == "E-mail (Google)").set_value("marcelo@gmail.com")
    next(w for w in at.text_input if w.label == "Nome do espaço novo").set_value("Marcelo")
    at.button[-1].click().run()
    assert not at.exception
    convite = espacos.convite_do_email("marcelo@gmail.com")
    assert convite is not None and convite.espaco is None and convite.nome_espaco == "Marcelo"

    at.radio(key="convite_destino").set_value("Entrar num espaço que já existe").run()
    assert "Nome do espaço novo" not in [w.label for w in at.text_input]
    assert "Espaço" in [w.label for w in at.selectbox]
