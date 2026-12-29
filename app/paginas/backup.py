"""Página Backup — exporta e importa tudo (banco + PDFs) num único `.zip`.

A lógica fica em `db/pacote.py`; aqui só a interface. O mesmo pacote pode
ser gerado/importado pelo terminal: `python -m scripts.pacote --help`.
"""

from __future__ import annotations

import io

import pandas as pd
import streamlit as st

from app.helpers import invalidar_cache
from db.pacote import (
    TABELAS_CONTADAS,
    InfoPacote,
    PacoteInvalido,
    contagens_atuais,
    exportar_pacote_bytes,
    importar_pacote,
    ler_pacote,
    nome_sugerido,
)

_PACOTE = "backup_pacote_gerado"


def _mb(n: int) -> str:
    return f"{n / 1024 / 1024:.1f} MB".replace(".", ",")


def _tabela_contagens(info: InfoPacote, atuais: dict[str, int] | None) -> None:
    linhas = []
    for tabela, rotulo in TABELAS_CONTADAS.items():
        if tabela not in info.contagens:
            continue
        linha = {"Dados": rotulo.capitalize(), "No pacote": info.contagens[tabela]}
        if atuais is not None:
            linha["Hoje no app"] = atuais.get(tabela, 0)
        linhas.append(linha)
    linha_pdf = {"Dados": "PDFs de fatura", "No pacote": len(info.pdfs)}
    if atuais is not None:
        linha_pdf["Hoje no app"] = None
    linhas.append(linha_pdf)
    st.dataframe(pd.DataFrame(linhas), hide_index=True, width="stretch")


def _exportar() -> None:
    st.subheader("Exportar")
    st.caption(
        "Gera um .zip com o banco (lançamentos, faturas, dívidas, categorias, metas, regras), "
        "os PDFs de fatura arquivados e as configurações. Guarde fora do servidor: no "
        "computador, num drive ou na nuvem."
    )
    if st.button("Gerar pacote", type="primary", key="backup_gerar"):
        with st.spinner("Gerando pacote…"):
            try:
                dados, info = exportar_pacote_bytes()
            except PacoteInvalido as exc:
                st.error(str(exc))
                return
        st.session_state[_PACOTE] = (dados, info, nome_sugerido())

    gerado = st.session_state.get(_PACOTE)
    if gerado:
        dados, info, nome = gerado
        st.success(
            f"Pacote pronto: {_mb(len(dados))}, com {len(info.pdfs)} PDFs "
            f"({_mb(info.tamanho_pdfs)}). Gerado em {info.criado_em.replace('T', ' ')}."
        )
        st.download_button(
            "Baixar pacote",
            data=dados,
            file_name=nome,
            mime="application/zip",
            icon=":material/download:",
            key="backup_baixar",
        )
        with st.expander("O que tem no pacote"):
            _tabela_contagens(info, None)


def _importar() -> None:
    st.subheader("Importar")
    st.caption(
        "Restaura um pacote gerado acima, por exemplo depois de limpar o banco ou ao "
        "instalar o app em outra máquina."
    )
    arquivo = st.file_uploader("Pacote (.zip)", type=["zip"], key="backup_upload")
    if arquivo is None:
        return
    conteudo = arquivo.getvalue()
    try:
        info = ler_pacote(io.BytesIO(conteudo))
    except PacoteInvalido as exc:
        st.error(str(exc))
        return

    st.markdown(f"**Pacote de {info.criado_em.replace('T', ' ')}**")
    _tabela_contagens(info, contagens_atuais())

    substituir = st.checkbox(
        "Substituir o banco atual pelo do pacote",
        value=True,
        key="backup_substituir",
        help="Desmarque para trazer só os PDFs e manter os dados de hoje.",
    )
    trazer_pdfs = st.checkbox(
        f"Copiar os {len(info.pdfs)} PDFs ({_mb(info.tamanho_pdfs)})",
        value=True,
        key="backup_pdfs",
        help="PDFs iguais aos que já existem são pulados; nenhum PDF atual é apagado.",
    )
    confirmado = True
    if substituir:
        st.warning(
            "Tudo o que está hoje no banco será trocado pelo conteúdo do pacote. "
            "Antes disso o app guarda uma cópia do banco atual em dados/backups/."
        )
        confirmado = st.checkbox(
            "Entendi, pode substituir", value=False, key="backup_confirmo"
        )
    if not (substituir or trazer_pdfs):
        st.info("Marque pelo menos uma opção.")
        return

    if st.button(
        "Importar pacote", type="primary", disabled=not confirmado, key="backup_importar"
    ):
        with st.spinner("Importando…"):
            try:
                r = importar_pacote(
                    io.BytesIO(conteudo), banco=substituir, pdfs=trazer_pdfs
                )
            except PacoteInvalido as exc:
                st.error(str(exc))
                return
        invalidar_cache()
        st.cache_data.clear()
        partes = []
        if r.banco_restaurado:
            partes.append("Banco restaurado.")
            if r.backup_anterior:
                partes.append(f"Cópia do banco anterior: `{r.backup_anterior.name}`.")
        if trazer_pdfs:
            partes.append(
                f"PDFs: {len(r.pdfs_copiados)} copiados, {r.pdfs_iguais} já existiam."
            )
        if r.pdfs_renomeados:
            partes.append(
                "Com nome repetido e conteúdo diferente, salvos como: "
                + ", ".join(f"`{n}`" for n in r.pdfs_renomeados)
                + "."
            )
        st.success(" ".join(partes))


def render() -> None:
    st.title("Backup")
    st.caption(
        "Exporte tudo num arquivo só e importe de volta quando precisar. "
        "O app também guarda cópias automáticas do banco em dados/backups/ antes de "
        "cada importação de fatura."
    )
    _exportar()
    st.divider()
    _importar()


render()
