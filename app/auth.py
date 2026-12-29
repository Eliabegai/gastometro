"""Autenticação e autorização do app Streamlit.

Usa OIDC nativo do Streamlit (`st.login` / `st.user`) com Google.

Quem pode entrar e em qual espaço (banco) fica em `db/espacos.py`: membros,
convites e o espaço principal. `GASTOMETRO_ALLOWED_EMAILS` continua valendo:
esses e-mails entram no espaço principal.

Desligue auth em dev/testes com `GASTOMETRO_AUTH_ENABLED=false` (tudo no
espaço principal, sem separação).
"""

from __future__ import annotations

import os

import streamlit as st

from db import espacos
from db.contexto import definir_espaco_da_sessao

ENV_AUTH_ENABLED = "GASTOMETRO_AUTH_ENABLED"
ENV_ALLOWED_EMAILS = "GASTOMETRO_ALLOWED_EMAILS"


def auth_habilitada() -> bool:
    """Auth ativa quando `GASTOMETRO_AUTH_ENABLED` é truthy (default: off)."""
    return os.getenv(ENV_AUTH_ENABLED, "false").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def emails_permitidos() -> frozenset[str]:
    """E-mails de `GASTOMETRO_ALLOWED_EMAILS` (lowercase, sem espaços extras)."""
    bruto = os.getenv(ENV_ALLOWED_EMAILS, "")
    if not bruto.strip():
        return frozenset()
    return frozenset(parte.strip().lower() for parte in bruto.split(",") if parte.strip())


def email_na_allowlist(email: str | None) -> bool:
    """True se `email` está em `GASTOMETRO_ALLOWED_EMAILS` (case-insensitive)."""
    if not email:
        return False
    permitidos = emails_permitidos()
    if not permitidos:
        return False
    return email.strip().lower() in permitidos


def email_logado() -> str | None:
    """E-mail do usuário logado (minúsculo), ou `None` sem login."""
    if not auth_habilitada() or not st.user.is_logged_in:
        return None
    return espacos.normalizar_email(getattr(st.user, "email", None)) or None


def usuario_eh_admin() -> bool:
    """Pode convidar e criar espaços. Sem login habilitado, sim (dev local)."""
    if not auth_habilitada():
        return True
    return espacos.eh_admin(email_logado())


def _tela_login() -> None:
    st.title("Gastômetro")
    st.subheader("Acesso restrito")
    st.caption(
        "Entre com sua conta Google para ver os dados financeiros. "
        "Só quem tem acesso ou convite consegue entrar."
    )
    st.button("Entrar com Google", type="primary", on_click=st.login)


def _tela_acesso_negado() -> None:
    email = getattr(st.user, "email", None) or "(desconhecido)"
    st.error(f"Acesso negado para **{email}**.")
    st.caption(
        "Este e-mail não tem acesso nem convite. "
        "Peça um convite a quem administra o Gastômetro."
    )
    st.button("Sair", on_click=st.logout)


def _tela_convite(convite: espacos.Convite) -> None:
    st.title("Gastômetro")
    st.subheader("Você recebeu um convite")
    if convite.espaco is None:
        st.markdown(
            f"**{convite.convidado_por}** convidou você para criar o espaço "
            f"**{convite.nome_espaco}**. Ele começa vazio: só você (e quem for "
            "convidado para ele) vê os dados que importar."
        )
    else:
        st.markdown(
            f"**{convite.convidado_por}** convidou você para o espaço "
            f"**{convite.espaco.nome}**. Você verá os mesmos dados de quem já está nele."
        )
    if st.button("Aceitar convite", type="primary"):
        try:
            espacos.aceitar_convite(convite.email)
        except espacos.EspacoError as exc:
            st.error(str(exc))
            return
        st.rerun()
    st.button("Sair", on_click=st.logout)


def exigir_acesso() -> None:
    """Bloqueia o app até login + acesso a um espaço e grava o espaço na sessão.

    Chame antes de carregar dados. O espaço é resolvido de novo a cada
    execução: acesso removido vale na hora.
    """
    if not auth_habilitada():
        return
    definir_espaco_da_sessao(None)
    if not st.user.is_logged_in:
        _tela_login()
        st.stop()
    email = getattr(st.user, "email", None)
    membro = espacos.membro_do_email(email)
    if membro is None:
        convite = espacos.convite_do_email(email)
        if convite is not None:
            _tela_convite(convite)
        else:
            _tela_acesso_negado()
        st.stop()
        return
    definir_espaco_da_sessao(membro.espaco)


def renderizar_barra_usuario() -> None:
    """Mostra nome, e-mail, espaço e botão Sair na sidebar (só com auth ligada)."""
    if not auth_habilitada() or not st.user.is_logged_in:
        return
    nome = getattr(st.user, "name", None) or "Usuário"
    email = getattr(st.user, "email", None) or ""
    membro = espacos.membro_do_email(email)
    with st.sidebar:
        st.caption(f"👤 {nome}")
        if email:
            st.caption(email)
        if membro is not None:
            st.caption(f"Espaço: {membro.espaco.nome}")
        st.button("Sair", on_click=st.logout, key="btn_logout_sidebar")
