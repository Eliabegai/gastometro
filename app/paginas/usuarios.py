"""Página Usuários — convites, espaços e acessos (só administradores).

Cada espaço tem banco, PDFs e backups próprios. Quem é do mesmo espaço vê
os mesmos dados. Regras em `db/espacos.py`.
"""

from __future__ import annotations

import pandas as pd
import streamlit as st

from app.auth import email_logado, usuario_eh_admin
from db import espacos

_NOVO = "Criar um espaço novo"
_EXISTENTE = "Entrar num espaço que já existe"
_ROTULO_PAPEL = {espacos.PAPEL_DONO: "Dono", espacos.PAPEL_MEMBRO: "Membro"}


def _membros() -> None:
    st.subheader("Quem tem acesso")
    membros = espacos.listar_membros()
    if not membros:
        st.info("Ninguém ainda. Com login desligado, todo mundo usa o espaço principal.")
        return
    st.dataframe(
        pd.DataFrame(
            {
                "E-mail": [m.email for m in membros],
                "Espaço": [m.espaco.nome for m in membros],
                "Papel": [_ROTULO_PAPEL.get(m.papel, m.papel) for m in membros],
            }
        ),
        hide_index=True,
        width="stretch",
    )
    with st.expander("Remover acesso"):
        st.caption(
            "A pessoa deixa de entrar. Os dados do espaço continuam guardados "
            "(exporte pelo Backup antes, se for apagar a pasta depois)."
        )
        alvo = st.selectbox(
            "E-mail",
            [m.email for m in membros],
            index=None,
            placeholder="Escolha…",
            key="usuarios_remover_alvo",
        )
        if st.button("Remover acesso", disabled=alvo is None, key="usuarios_remover"):
            try:
                espacos.remover_membro(str(alvo))
            except espacos.EspacoError as exc:
                st.error(str(exc))
            else:
                st.toast(f"Acesso de {alvo} removido.")
                st.rerun()


def _convites() -> None:
    convites = espacos.listar_convites()
    if not convites:
        return
    st.subheader("Convites pendentes")
    st.dataframe(
        pd.DataFrame(
            {
                "E-mail": [c.email for c in convites],
                "Para": [c.destino for c in convites],
                "Papel": [_ROTULO_PAPEL.get(c.papel, c.papel) for c in convites],
                "Convidado por": [c.convidado_por for c in convites],
                "Em": [c.criado_em.replace("T", " ") for c in convites],
            }
        ),
        hide_index=True,
        width="stretch",
    )
    alvo = st.selectbox(
        "Cancelar convite de",
        [c.email for c in convites],
        index=None,
        placeholder="Escolha…",
        key="usuarios_cancelar_alvo",
    )
    if st.button("Cancelar convite", disabled=alvo is None, key="usuarios_cancelar"):
        espacos.cancelar_convite(str(alvo))
        st.rerun()


def _convidar() -> None:
    st.subheader("Convidar")
    st.caption(
        "A pessoa entra no endereço do app com a conta Google desse e-mail e aceita "
        "o convite. Enquanto o app estiver em modo de teste no Google Cloud, inclua o "
        "e-mail também em *Google Auth Platform → Público-alvo → Usuários de teste* "
        "(console.cloud.google.com/auth/audience), ou publique o app."
    )
    lista = espacos.listar_espacos()
    # Fora do form: o destino precisa reexecutar a página para trocar os campos.
    destino = st.radio("Destino", [_NOVO, _EXISTENTE], horizontal=True, key="convite_destino")
    with st.form("form_convite", clear_on_submit=True):
        email = st.text_input("E-mail (Google)", placeholder="pessoa@gmail.com")
        nome_novo: str | None = None
        espaco: espacos.Espaco | None = None
        papel = espacos.PAPEL_MEMBRO
        if destino == _NOVO:
            nome_novo = st.text_input(
                "Nome do espaço novo",
                placeholder="Casa da Maria",
                help="A pessoa vira dona do espaço e começa com ele vazio.",
            )
        else:
            espaco = st.selectbox("Espaço", lista, format_func=lambda e: e.nome)
            papel = st.radio(
                "Papel",
                [espacos.PAPEL_MEMBRO, espacos.PAPEL_DONO],
                format_func=lambda p: _ROTULO_PAPEL[p],
                horizontal=True,
                help="Dono e membro veem e editam os mesmos dados; dono do principal "
                "também administra convites.",
            )
        enviar = st.form_submit_button("Criar convite", type="primary")
    if enviar:
        try:
            convite = espacos.convidar(
                email,
                convidado_por=email_logado() or "admin",
                espaco_id=espaco.id if espaco is not None else None,
                nome_novo_espaco=nome_novo,
                papel=papel,
            )
        except espacos.EspacoError as exc:
            st.error(str(exc))
            return
        st.success(
            f"Convite criado para {convite.email} ({convite.destino}). "
            "Avise a pessoa para entrar no app com esse e-mail."
        )


def render() -> None:
    st.title("Usuários")
    if not usuario_eh_admin():
        st.error("Só administradores podem ver esta página.")
        st.stop()
    st.caption(
        "Cada espaço tem banco, PDFs e backups próprios: ninguém vê os dados de outro "
        "espaço. Quem está no mesmo espaço vê e edita os mesmos dados."
    )
    _membros()
    st.divider()
    _convites()
    _convidar()


render()
