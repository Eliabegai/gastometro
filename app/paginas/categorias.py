"""Página Categorias — overview + edição de overrides + recategorizar.

Funcionalidades:
  - Filtro de período (Ano + Visão Ano inteiro/Mensal + Mês) idêntico
    ao do Dashboard. Todas as tabelas/listas dessa página respeitam
    o recorte selecionado.
  - Lista de categorias existentes com soma acumulada no período.
  - Top descrições em 'Outros Gastos' (não categorizadas).
  - Editor de overrides: para cada descrição, escolher categoria;
    salvar grava `OverrideCategoria` no banco.
  - Botão "Recategorizar histórico" — re-aplica overrides + dicionário
    em todos os lançamentos (essa ação ignora o filtro, é global).

Quem prefere o fluxo de Excel pode continuar editando a coluna
`Categoria` no XLSX e rodando `gastometro aprender`.
"""

from __future__ import annotations

import streamlit as st
from sqlmodel import select

from analytics.recorrentes import chave_merchant
from app.estado import (
    CHAVE_MES,
    CHAVE_MODO,
    CHAVES_GLOBAIS,
    MAPA_GLOBAIS,
    botao_limpar_filtros,
    hidratar_globais,
    persistir_globais,
)
from app.helpers import (
    cache_por_espaco,
    carregar_lancamentos,
    filtrar_por_ano,
    invalidar_cache,
    ref_para_nome_br,
    selecionar_ano,
    selecionar_mes,
)
from db.engine import get_session
from db.models import Categoria
from db.repository import (
    listar_overrides_dict,
    recategorizar_todos,
    salvar_override,
    salvar_override_merchant,
)

MODO_ANUAL = "Ano inteiro"
MODO_MENSAL = "Mensal"


@cache_por_espaco(ttl=30, show_spinner=False)
def _categorias_disponiveis() -> list[str]:
    """Nomes de todas as categorias do banco (despesa + receita)."""
    with get_session() as session:
        nomes = session.exec(select(Categoria.nome)).all()
    return sorted(nomes)


def _aplicar_filtros(df):
    """Renderiza os controles de período no topo e devolve `(df_recorte,
    rotulo_periodo)`.

    Compartilha as **mesmas chaves globais** do Dashboard (`CHAVE_ANO`,
    `CHAVE_MES`, `CHAVE_MODO` em `app.estado`) — alterações aqui
    refletem lá e vice-versa.
    """
    col_ano, col_modo, col_mes, col_limpar = st.columns([1, 1, 1, 0.7])
    with col_ano:
        ano = selecionar_ano(df)

    df_recorte = filtrar_por_ano(df, ano)

    with col_modo:
        modo = st.radio(
            "Visão",
            [MODO_ANUAL, MODO_MENSAL],
            index=0,
            horizontal=True,
            key=CHAVE_MODO,
        )

    ref_selecionada: str | None = None
    if modo == MODO_MENSAL:
        with col_mes:
            ref_selecionada = selecionar_mes(df_recorte)

    with col_limpar:
        st.markdown("&nbsp;", unsafe_allow_html=True)
        if botao_limpar_filtros(
            CHAVES_GLOBAIS + (f"{CHAVE_MES}__widget",),
            MAPA_GLOBAIS.values(),
            key="btn_limpar_categorias",
            rotulo_auxiliar="Volta ao ano corrente, visão anual",
        ):
            st.rerun()

    rotulo = (
        f"em {ano}" if ano is not None else "no histórico inteiro"
    )
    if modo == MODO_MENSAL and ref_selecionada:
        df_recorte = df_recorte[df_recorte["referencia_mes"] == ref_selecionada]
        rotulo = f"em {ref_para_nome_br(ref_selecionada)}"

    return df_recorte, rotulo


def _resumo_categorias(df, rotulo_periodo: str) -> None:
    if df.empty:
        return
    agg = (
        df[df["tipo"] == "despesa"]
        .groupby("categoria")["valor"]
        .agg(soma="sum", qtde="count")
        .reset_index()
    )
    if agg.empty:
        st.info(f"Nenhuma despesa {rotulo_periodo}.")
        return
    agg["ticket_medio"] = agg["soma"] / agg["qtde"]
    agg = agg.sort_values("soma", ascending=False)
    agg = agg.rename(
        columns={
            "categoria": "Categoria",
            "soma": "Total (R$)",
            "qtde": "Lançamentos",
            "ticket_medio": "Ticket médio (R$)",
        }
    )
    st.subheader(f"Categorias por gasto {rotulo_periodo}")
    st.dataframe(
        agg,
        width="stretch",
        hide_index=True,
        column_config={
            "Total (R$)": st.column_config.NumberColumn(format="R$ %.2f"),
            "Ticket médio (R$)": st.column_config.NumberColumn(
                format="R$ %.2f"
            ),
            "Lançamentos": st.column_config.NumberColumn(format="%d"),
        },
    )


def _top_outros_gastos(
    df, rotulo_periodo: str, top_n: int = 30
) -> None:
    """Top descrições caídas em `Outros Gastos`. Editor rápido pra categorizar."""
    sub = df[(df["categoria"] == "Outros Gastos") & (df["tipo"] == "despesa")]
    if sub.empty:
        st.info(
            f"Nenhuma descrição em 'Outros Gastos' {rotulo_periodo} "
            "(todas categorizadas ou nada no recorte)."
        )
        return

    # Agrupa por comerciante: "UBER *TRIP 123" e "UBER *TRIP 456" viram uma
    # linha só. A descrição exibida é a variante de maior valor.
    sub = sub.assign(
        _chave=sub["descricao"].astype(str).map(chave_merchant)
    )
    sub["_chave"] = sub["_chave"].where(
        sub["_chave"] != "", sub["descricao"].astype(str)
    )
    exemplos = (
        sub.sort_values("valor", ascending=False)
        .drop_duplicates("_chave")
        .set_index("_chave")["descricao"]
    )
    agg = (
        sub.groupby("_chave")
        .agg(
            soma=("valor", "sum"),
            qtde=("valor", "count"),
            variantes=("descricao", "nunique"),
        )
        .reset_index()
        .sort_values("soma", ascending=False)
        .head(top_n)
    )
    agg["descricao"] = agg["_chave"].map(exemplos)
    agg = agg[["descricao", "soma", "qtde", "variantes"]]

    categorias = _categorias_disponiveis()
    st.subheader(
        f"Top {len(agg)} 'Outros Gastos' {rotulo_periodo} (categorize rápido)"
    )
    st.caption(
        "Cada linha é um **comerciante** (variantes de grafia agrupadas): a "
        "categoria escolhida vale para todas elas. "
        "Escolha a categoria certa e clique em **Salvar overrides** abaixo. "
        "A re-categorização do histórico roda ao final."
    )

    edits = st.data_editor(
        agg.assign(nova_categoria=""),
        column_config={
            "descricao": st.column_config.TextColumn(
                "Descrição", disabled=True, width="large"
            ),
            "soma": st.column_config.NumberColumn(
                "Total (R$)", format="R$ %.2f", disabled=True
            ),
            "qtde": st.column_config.NumberColumn(
                "Qtde.", disabled=True, width="small"
            ),
            "variantes": st.column_config.NumberColumn(
                "Variantes",
                disabled=True,
                width="small",
                help="Grafias diferentes do mesmo comerciante.",
            ),
            "nova_categoria": st.column_config.SelectboxColumn(
                "Categoria",
                options=[""] + categorias,
                required=False,
            ),
        },
        hide_index=True,
        width="stretch",
        key="editor_outros",
    )

    if st.button("💾 Salvar overrides", type="primary", key="btn_salvar"):
        salvos = 0
        for _, row in edits.iterrows():
            descricao = str(row["descricao"]).strip()
            nova = str(row["nova_categoria"]).strip()
            if not descricao or not nova:
                continue
            salvar_override_merchant(descricao, nova)
            salvos += 1
        if salvos == 0:
            st.warning("Nenhuma linha tinha nova categoria preenchida.")
        else:
            invalidar_cache()
            _categorias_disponiveis.clear()
            with st.spinner("Re-categorizando o histórico…"):
                res = recategorizar_todos()
            st.success(
                f"{salvos} override(s) salvos. "
                f"{res['mudados']} de {res['total']} lançamentos atualizados."
            )
            st.rerun()


def _overrides_existentes() -> None:
    overrides = listar_overrides_dict()
    if not overrides:
        st.info("Nenhum override manual registrado ainda.")
        return

    st.subheader(f"Overrides ativos ({len(overrides)})")
    st.caption(
        "Descrições normalizadas (sem acento, lowercase) e a categoria "
        "atribuída. Pra remover, sobrescreva no editor de cima."
    )
    import pandas as pd

    df = pd.DataFrame(
        [
            {
                "Regra": "Comerciante" if d.startswith("m:") else "Descrição exata",
                "Descrição normalizada": d.removeprefix("m:"),
                "Categoria": c,
            }
            for d, c in sorted(overrides.items())
        ]
    )
    st.dataframe(df, width="stretch", hide_index=True, height=300)


def _adicionar_manual() -> None:
    """Form pra inserir um override sem precisar da tabela de Outros Gastos."""
    st.subheader("Adicionar override manual")
    categorias = _categorias_disponiveis()
    with st.form("form_override_manual"):
        descricao = st.text_input(
            "Descrição (como aparece na fatura)",
            placeholder="ex: G B Tucurivi Comercio",
        )
        categoria = st.selectbox("Categoria", options=categorias, index=0)
        todas_variantes = st.checkbox(
            "Valer para todas as variantes do comerciante",
            value=True,
            help="Desmarque para aplicar só a esta descrição exata.",
        )
        ok = st.form_submit_button("Adicionar override", type="primary")

    if ok and descricao.strip() and categoria:
        if todas_variantes:
            salvar_override_merchant(descricao.strip(), categoria)
        else:
            salvar_override(descricao.strip(), categoria)
        invalidar_cache()
        with st.spinner("Re-categorizando o histórico…"):
            res = recategorizar_todos()
        st.success(
            f"Override salvo. {res['mudados']} de {res['total']} "
            f"lançamentos atualizados."
        )
        st.rerun()


def _botao_recategorizar() -> None:
    st.subheader("Forçar re-categorização")
    st.caption(
        "Usar quando você editou regras em `categorias.py` (dicionário fixo) "
        "e quer propagar pro histórico inteiro."
    )
    if st.button("🔄 Re-categorizar todos os lançamentos"):
        invalidar_cache()
        with st.spinner("Re-aplicando regras…"):
            res = recategorizar_todos()
        st.success(
            f"{res['mudados']} de {res['total']} lançamentos atualizados."
        )
        st.rerun()


def render() -> None:
    st.title("Categorias")

    # Hidrata filtros globais a partir da URL (compartilhados com Dashboard).
    hidratar_globais()

    df = carregar_lancamentos()
    if df is None or df.empty:
        st.info(
            "Banco vazio. Rode `gastometro` ou "
            "`python -m imports.migrar_excel_legado`."
        )
        return

    df_recorte, rotulo_periodo = _aplicar_filtros(df)
    if df_recorte.empty:
        st.info(
            f"Nenhum lançamento {rotulo_periodo}. Ajuste o filtro pra ver "
            "as categorias."
        )
        st.divider()
        # Mesmo sem dados no recorte, mostramos overrides/recategorizar
        # — são ações globais, não dependem do período.
        tabs = st.tabs(["Overrides ativos", "Adicionar manual", "Re-categorizar"])
        with tabs[0]:
            _overrides_existentes()
        with tabs[1]:
            _adicionar_manual()
        with tabs[2]:
            _botao_recategorizar()
        persistir_globais()
        return

    _resumo_categorias(df_recorte, rotulo_periodo)
    st.divider()

    tabs = st.tabs(
        ["Outros Gastos", "Overrides ativos", "Adicionar manual", "Re-categorizar"]
    )
    with tabs[0]:
        _top_outros_gastos(df_recorte, rotulo_periodo)
    with tabs[1]:
        _overrides_existentes()
    with tabs[2]:
        _adicionar_manual()
    with tabs[3]:
        _botao_recategorizar()

    persistir_globais()


render()
