"""Página Dívidas — cadastro pelo contrato e destruidor (avalanche/snowball).

A ficha pede o que está escrito no contrato (Quadro Resumo) ou no extrato.
Parcelas pagas, saldo devedor, quanto falta e a data de término são
calculados pelo app e avançam sozinhos a cada vencimento.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

import pandas as pd
import plotly.express as px
import streamlit as st
from sqlmodel import select

from analytics.dividas import (
    ALERTAS_BLOQUEANTES,
    ESTRATEGIA_AVALANCHE,
    ESTRATEGIA_MINIMO,
    ESTRATEGIA_SNOWBALL,
    FONTE_BANCO,
    FONTE_CALCULADO,
    FONTE_INFORMADO,
    GRUPO_IMOVEL,
    GRUPO_PARCELADO,
    GRUPO_ROTATIVO,
    ROTULO_INDEXADOR,
    ROTULO_SISTEMA,
    ROTULO_STATUS,
    DadosDivida,
    ResultadoEstrategia,
    SituacaoDivida,
    anual_de_mensal,
    cenarios_extra,
    comparar_estrategias,
    cronograma_eventos,
    enriquecer_dividas,
    formatar_pct,
    grupo_do_tipo,
    indexador_padrao_tipo,
    mensal_de_anual,
    mes_ano,
    resumo_estoque,
    rotulo_tipo_divida,
    sistema_padrao_tipo,
    situacao_divida,
    somar_meses,
    sugerir_a_partir_de_recorrentes,
)
from analytics.fluxo import renda_media_mensal
from app.helpers import (
    carregar_lancamentos,
    formatar_brl,
    formatar_brl_md,
    invalidar_cache,
)
from db.engine import get_session
from db.models import (
    INDEXADORES_DIVIDA,
    SISTEMAS_AMORTIZACAO,
    STATUS_DIVIDA,
    STATUS_DIVIDA_ATIVA,
    TIPO_DIVIDA_CARTAO,
    TIPO_DIVIDA_CHEQUE_ESPECIAL,
    TIPO_DIVIDA_CONSIGNADO,
    TIPO_DIVIDA_ESTUDANTIL,
    TIPO_DIVIDA_IMOVEL,
    TIPO_DIVIDA_OUTRO,
    TIPO_DIVIDA_PESSOAL,
    TIPO_DIVIDA_VEICULO,
    TIPOS_DIVIDA,
    Categoria,
    Pessoa,
)
from db.repository import (
    excluir_divida,
    listar_dividas_df,
    marcar_divida_quitada,
    salvar_divida,
)

_SEM_PESSOA = "(casal / não atribuir)"
_SEM_CATEGORIA = "(nenhuma)"
_NOVA = "+ Nova dívida"
_FONTE_FORM = "_divida_form_src"
_AO_MES = "% ao mês"
_AO_ANO = "% ao ano"

ORDEM_TIPOS = [
    TIPO_DIVIDA_PESSOAL,
    TIPO_DIVIDA_CONSIGNADO,
    TIPO_DIVIDA_VEICULO,
    TIPO_DIVIDA_IMOVEL,
    TIPO_DIVIDA_ESTUDANTIL,
    TIPO_DIVIDA_CARTAO,
    TIPO_DIVIDA_CHEQUE_ESPECIAL,
    TIPO_DIVIDA_OUTRO,
]

EXTRAS_CENARIO = [0.0, 200.0, 500.0, 1000.0, 2000.0]

# Sugestões do campo Credor. A pessoa pode digitar outro nome; os credores
# já usados nas fichas entram na lista também.
BANCOS_CONHECIDOS = [
    "Agibank",
    "Ailos",
    "Banco do Brasil",
    "Banco Pan",
    "Banrisul",
    "Bradesco",
    "BRB",
    "BTG Pactual",
    "BV Financeira",
    "C6 Bank",
    "Caixa",
    "Creditas",
    "Crefisa",
    "Daycoval",
    "Inter",
    "Itaú",
    "Mercado Pago",
    "Neon",
    "Nubank",
    "PicPay",
    "Porto Bank",
    "Safra",
    "Santander",
    "Sicoob",
    "Sicredi",
    "Will Bank",
]

ROTULO_FONTE = {
    FONTE_BANCO: "do banco",
    FONTE_CALCULADO: "calculado",
    FONTE_INFORMADO: "informado",
}

ROTULO_ESTRATEGIA = {
    ESTRATEGIA_AVALANCHE: "Avalanche",
    ESTRATEGIA_SNOWBALL: "Snowball",
    ESTRATEGIA_MINIMO: "Só o mínimo",
}


# --------------------------------------------------------------------------
# Conversões
# --------------------------------------------------------------------------


def _vazio(valor: Any) -> bool:
    if valor is None:
        return True
    try:
        return bool(pd.isna(valor))
    except (TypeError, ValueError):
        return False


def _int_ou_none(valor: Any) -> int | None:
    if _vazio(valor):
        return None
    try:
        return int(valor)
    except (TypeError, ValueError):
        return None


def _float_ou_none(valor: Any) -> float | None:
    if _vazio(valor):
        return None
    try:
        return float(valor)
    except (TypeError, ValueError):
        return None


def _float_ou_zero(valor: Any) -> float:
    return _float_ou_none(valor) or 0.0


def _data_ou_none(valor: Any) -> date | None:
    if _vazio(valor):
        return None
    if isinstance(valor, datetime):
        return valor.date()
    if isinstance(valor, date):
        return valor
    try:
        return pd.Timestamp(valor).date()
    except (TypeError, ValueError):
        return None


def _md(texto: str) -> str:
    """Escapa `$` para o markdown do Streamlit não virar LaTeX."""
    return texto.replace("$", r"\$")


def _tipos_ordenados() -> list[str]:
    vistos = [t for t in ORDEM_TIPOS if t in TIPOS_DIVIDA]
    extras = sorted(TIPOS_DIVIDA.difference(vistos))
    return vistos + extras


@st.cache_data(ttl=30, show_spinner=False)
def _pessoas() -> list[str]:
    with get_session() as session:
        nomes = session.exec(select(Pessoa.nome).where(Pessoa.ativo == True)).all()  # noqa: E712
    return sorted(nomes)


@st.cache_data(ttl=30, show_spinner=False)
def _categorias_despesa() -> list[str]:
    with get_session() as session:
        nomes = session.exec(select(Categoria.nome).where(Categoria.tipo == "despesa")).all()
    return sorted(nomes)


def _pessoa_id(nome: str) -> int | None:
    if not nome or nome == _SEM_PESSOA:
        return None
    with get_session() as session:
        p = session.exec(select(Pessoa).where(Pessoa.nome == nome)).first()
        return p.id if p else None


def _categoria_id(nome: str) -> int | None:
    if not nome or nome == _SEM_CATEGORIA:
        return None
    with get_session() as session:
        c = session.exec(select(Categoria).where(Categoria.nome == nome)).first()
        return c.id if c else None


def _meses_em_texto(meses: int | None) -> str:
    if meses is None or meses <= 0:
        return "—"
    anos, m = divmod(int(meses), 12)
    if anos and m:
        return f"{anos}a {m}m"
    if anos:
        return f"{anos} ano" if anos == 1 else f"{anos} anos"
    return f"{meses} mês" if meses == 1 else f"{meses} meses"


def _rotulo_editar(nome: str, divida_id: int) -> str:
    return f"{nome} (#{int(divida_id)})"


def _brl_ou_traco(valor: Any) -> str:
    v = _float_ou_none(valor)
    return formatar_brl(v) if v is not None else "—"


def _serie_brl(serie: pd.Series) -> pd.Series:
    return serie.map(_brl_ou_traco)


_COLUNA_BRL = st.column_config.TextColumn(alignment="right")
_pct = formatar_pct


# --------------------------------------------------------------------------
# Resumo e tabela
# --------------------------------------------------------------------------


def _kpis(resumo: dict[str, float]) -> None:
    c1, c2, c3 = st.columns(3)
    c1.metric(
        "Para quitar hoje",
        formatar_brl(resumo["saldo"]),
        help="Soma dos saldos devedores: o que você pagaria para zerar tudo hoje, "
        "já com o desconto dos juros futuros.",
    )
    c2.metric(
        "Falta pagar",
        formatar_brl(resumo["falta_pagar"]),
        help="Soma de todas as parcelas que ainda vão vencer, com juros.",
    )
    c3.metric(
        "Juros que ainda faltam",
        formatar_brl(resumo["juros_futuros"]),
        help="Falta pagar − para quitar hoje (sem seguros). É o que você deixa de "
        "pagar quitando antes.",
    )
    qtde = int(resumo["qtde"])
    if qtde:
        rotulo = "dívida ativa" if qtde == 1 else "dívidas ativas"
        st.caption(
            _md(
                f"{qtde} {rotulo} · parcelas no mês {formatar_brl(resumo['parcela'])} · "
                f"juros médio {_pct(resumo['taxa_media'], 2)} a.m. "
                f"({_pct(anual_de_mensal(resumo['taxa_media']), 1)} a.a.), ponderado pelo saldo · "
                f"este mês as dívidas geram {formatar_brl(resumo['juros_mes'])} de juros."
            )
        )


def _ordenar_por_prioridade(df: pd.DataFrame) -> pd.DataFrame:
    return df.sort_values(
        ["taxa_prioridade_am", "saldo_atual"], ascending=[False, True], kind="stable"
    )


def _tabela_cadastro(enr: pd.DataFrame) -> None:
    if enr.empty:
        st.info("Nenhuma dívida cadastrada ainda.")
        return
    v = _ordenar_por_prioridade(enr).copy()
    prioridade: list[str] = []
    n = 0
    for saldo in v["saldo_atual"]:
        if float(saldo) > 0.01:
            n += 1
            prioridade.append(f"{n}º")
        else:
            prioridade.append("—")
    v["Prioridade"] = prioridade

    def parcelas(row) -> str:
        tot = _int_ou_none(row["parcelas_totais"])
        pagas = _int_ou_none(row["parcelas_pagas_hoje"])
        if not tot:
            return "—"
        return f"{pagas or 0}/{tot}"

    v["Parcelas"] = v.apply(parcelas, axis=1)
    v["% quitado"] = v["pct_quitado"].map(lambda p: p * 100 if _float_ou_none(p) is not None else None)
    v["Já pago"] = _serie_brl(v["ja_pago"])
    v["Falta pagar"] = _serie_brl(v["falta_pagar"])
    v["Para quitar hoje"] = _serie_brl(v["saldo_atual"])
    v["Origem do saldo"] = v["fonte_saldo"].map(lambda f: ROTULO_FONTE.get(f, "—"))
    v["Juros futuros"] = _serie_brl(v["juros_futuros"])
    v["Juros a.m."] = v["taxa_am"].map(lambda t: f"{_pct(float(t), 2)}")
    v["Custo a.m."] = v["taxa_prioridade_am"].map(lambda t: f"{_pct(float(t), 2)}")
    v["Termina em"] = v["termina_em"].map(lambda d: mes_ano(_data_ou_none(d)))
    v["Tipo"] = v["tipo"].map(rotulo_tipo_divida)
    v["Status"] = v["status"].map(lambda s: ROTULO_STATUS.get(s, s))
    v["Avisos"] = v["alertas"].map(lambda a: "⚠️" if a else "")
    v = v.rename(columns={"nome": "Nome", "credor": "Credor", "pessoa": "Titular"})
    colunas = [
        "Prioridade",
        "Nome",
        "Avisos",
        "Parcelas",
        "% quitado",
        "Já pago",
        "Falta pagar",
        "Para quitar hoje",
        "Juros futuros",
        "Juros a.m.",
        "Custo a.m.",
        "Termina em",
        "Origem do saldo",
        "Credor",
        "Tipo",
        "Titular",
        "Status",
    ]
    st.dataframe(
        v[colunas],
        hide_index=True,
        width="stretch",
        column_config={
            "Prioridade": st.column_config.TextColumn(
                help="Ordem para quitar: da maior taxa (custo a.m.) para a menor."
            ),
            "% quitado": st.column_config.ProgressColumn(
                min_value=0,
                max_value=100,
                format="%.0f%%",
                help="Pelo valor financiado, quando informado; senão pelas parcelas.",
            ),
            "Já pago": st.column_config.TextColumn(
                alignment="right", help="Parcelas pagas × valor da parcela."
            ),
            "Falta pagar": st.column_config.TextColumn(
                alignment="right", help="Todas as parcelas que ainda vão vencer, com juros."
            ),
            "Para quitar hoje": st.column_config.TextColumn(
                alignment="right",
                help="Saldo devedor de hoje: parcelas restantes descontados os juros futuros. "
                "É o que o banco cobra para quitar.",
            ),
            "Juros futuros": st.column_config.TextColumn(
                alignment="right",
                help="Falta pagar − para quitar hoje. O que você economiza quitando agora.",
            ),
            "Juros a.m.": st.column_config.TextColumn(
                alignment="right", help="Juros efetivos ao mês do contrato."
            ),
            "Custo a.m.": st.column_config.TextColumn(
                alignment="right",
                help="CET ao mês quando informado (juros + IOF + tarifas); senão os juros. "
                "Define a prioridade.",
            ),
            "Origem do saldo": st.column_config.TextColumn(
                help="'do banco' = valor de quitação informado; 'calculado' = pelas parcelas "
                "e pela taxa."
            ),
        },
    )
    st.caption(
        "Parcelas pagas avançam sozinhas a cada vencimento. A data é a do contrato; "
        "se o débito cair em fim de semana, o app pode contar a parcela 1 a 3 dias antes do banco."
    )

    com_alerta = v[v["Avisos"] != ""]
    if not com_alerta.empty:
        with st.expander("Avisos sobre os dados", expanded=True):
            for _, row in com_alerta.iterrows():
                itens = "\n".join(f"- {_md(a)}" for a in row["alertas"])
                st.warning(f"**{_md(str(row['Nome']))}**\n\n{itens}")


def _tabela_quitadas(df: pd.DataFrame) -> None:
    v = df.rename(columns={"nome": "Nome", "credor": "Credor"}).copy()
    v["Tipo"] = df["tipo"].map(rotulo_tipo_divida)
    v["Parcela"] = _serie_brl(df["parcela_mensal"])
    st.dataframe(
        v[["Nome", "Tipo", "Credor", "Parcela"]],
        hide_index=True,
        width="stretch",
        column_config={"Parcela": _COLUNA_BRL},
    )


# --------------------------------------------------------------------------
# Ficha
# --------------------------------------------------------------------------


def _defaults_ficha() -> dict:
    return {
        "nome": "",
        "tipo": TIPO_DIVIDA_PESSOAL,
        "credor": "",
        "status": STATUS_DIVIDA_ATIVA,
        "saldo": 0.0,
        "saldo_em": None,
        "taxa_juros_am": 0.0,
        "cet_am": None,
        "parcela_mensal": 0.0,
        "indexador": None,
        "sistema_amortizacao": None,
        "dia_vencimento": None,
        "parcelas_totais": None,
        "parcelas_pagas": None,
        "parcelas_pagas_em": None,
        "pagas_hoje": None,
        "data_primeira_parcela": None,
        "data_fim_prevista": None,
        "data_contratacao": None,
        "valor_financiado": None,
        "seguros_mensais": None,
        "pessoa": _SEM_PESSOA,
        "categoria": _SEM_CATEGORIA,
        "observacao": "",
    }


def _row_para_ficha(row) -> dict:
    pessoa = str(row.get("pessoa") or "").strip() or _SEM_PESSOA
    categoria = str(row.get("categoria") or "").strip() or _SEM_CATEGORIA
    taxa_am = _float_ou_none(row.get("taxa_juros_am"))
    if not taxa_am:
        taxa_am = mensal_de_anual(_float_ou_zero(row.get("taxa_juros_aa")))
    return {
        "nome": str(row.get("nome") or ""),
        "tipo": str(row.get("tipo") or TIPO_DIVIDA_PESSOAL),
        "credor": str(row.get("credor") or ""),
        "status": str(row.get("status") or STATUS_DIVIDA_ATIVA),
        "saldo": _float_ou_zero(row.get("saldo")),
        "saldo_em": _data_ou_none(row.get("saldo_em")),
        "taxa_juros_am": round(taxa_am, 4),
        "cet_am": _float_ou_none(row.get("cet_am")),
        "parcela_mensal": _float_ou_zero(row.get("parcela_mensal")),
        "indexador": str(row.get("indexador") or "") or None,
        "sistema_amortizacao": str(row.get("sistema_amortizacao") or "") or None,
        "dia_vencimento": _int_ou_none(row.get("dia_vencimento")),
        "parcelas_totais": _int_ou_none(row.get("parcelas_totais")),
        "parcelas_pagas": _int_ou_none(row.get("parcelas_pagas")),
        "parcelas_pagas_em": _data_ou_none(row.get("parcelas_pagas_em")),
        "pagas_hoje": _int_ou_none(row.get("parcelas_pagas_hoje")),
        "data_primeira_parcela": _data_ou_none(row.get("data_primeira_parcela")),
        "data_fim_prevista": _data_ou_none(row.get("data_fim_prevista")),
        "data_contratacao": _data_ou_none(row.get("data_contratacao")),
        "valor_financiado": _float_ou_none(row.get("valor_financiado")),
        "seguros_mensais": _float_ou_none(row.get("seguros_mensais")),
        "pessoa": pessoa,
        "categoria": categoria,
        "observacao": str(row.get("observacao") or ""),
    }


def _normalizar_prefill(dados: dict) -> dict:
    """Sugestões antigas mandam `taxa_juros_aa`; a ficha guarda ao mês."""
    out = dict(dados)
    if "taxa_juros_am" not in out and "taxa_juros_aa" in out:
        out["taxa_juros_am"] = mensal_de_anual(_float_ou_zero(out.pop("taxa_juros_aa")))
    return out


def _idx(opcoes: list[str], valor: str | None, fallback: int = 0) -> int:
    return opcoes.index(valor) if valor in opcoes else fallback


def _opcoes_credor(cadastrados: list[str], atual: str) -> list[str]:
    """Bancos conhecidos + credores já usados + o valor atual, sem repetir."""
    vistos: dict[str, str] = {}
    for nome in [*BANCOS_CONHECIDOS, *cadastrados, atual]:
        limpo = (nome or "").strip()
        if limpo and limpo.casefold() not in vistos:
            vistos[limpo.casefold()] = limpo
    return sorted(vistos.values(), key=str.casefold)


def _carregar_ficha(dados: dict) -> None:
    """Novo conjunto de widgets a cada carga — senão o Streamlit ignora `value=`."""
    st.session_state["divida_form_rev"] = int(st.session_state.get("divida_form_rev", 0)) + 1
    st.session_state["_divida_ficha"] = {**_defaults_ficha(), **_normalizar_prefill(dados)}


def _k(rev: int, campo: str) -> str:
    return f"dv{rev}_{campo}"


def _campo_taxa(rev: int, grupo: str, ficha: dict, padrao_unidade: str) -> tuple[float, float | None]:
    """Juros e CET, ao mês ou ao ano. Devolve as duas taxas ao mês (%)."""
    unidade = st.radio(
        "Taxa do contrato em",
        [_AO_MES, _AO_ANO],
        index=0 if padrao_unidade == _AO_MES else 1,
        horizontal=True,
        key=_k(rev, f"{grupo}_unidade"),
    )
    ao_ano = unidade == _AO_ANO
    taxa_am = _float_ou_zero(ficha.get("taxa_juros_am"))
    cet_am = _float_ou_none(ficha.get("cet_am"))
    sufixo = "ao ano" if ao_ano else "ao mês"
    c1, c2 = st.columns(2)
    with c1:
        taxa = st.number_input(
            f"Juros {sufixo} (%)",
            min_value=0.0,
            step=0.01,
            format="%.3f",
            value=round(anual_de_mensal(taxa_am) if ao_ano else taxa_am, 3),
            key=_k(rev, f"{grupo}_taxa_{'aa' if ao_ano else 'am'}"),
            help="No Nubank: 'Juros Mensal'. Taxa efetiva. Em parcelados, deixe 0 para o app "
            "calcular pelo valor financiado.",
        )
    with c2:
        cet = st.number_input(
            f"CET {sufixo} (%), opcional",
            min_value=0.0,
            step=0.01,
            format="%.3f",
            value=(
                round(anual_de_mensal(cet_am) if ao_ano else cet_am, 3) if cet_am else None
            ),
            key=_k(rev, f"{grupo}_cet_{'aa' if ao_ano else 'am'}"),
            help="Custo Efetivo Total: juros + IOF + tarifas. Usado para decidir qual dívida "
            "quitar primeiro.",
        )
    taxa_mes = mensal_de_anual(taxa) if ao_ano else float(taxa)
    cet_mes = None
    if cet:
        cet_mes = mensal_de_anual(cet) if ao_ano else float(cet)
    return taxa_mes, cet_mes


def _sistema_indexador(rev: int, grupo: str, ficha: dict, tipo: str) -> tuple[str, str]:
    sist_opts = sorted(SISTEMAS_AMORTIZACAO)
    index_opts = sorted(INDEXADORES_DIVIDA)
    mesmo_tipo = ficha.get("tipo") == tipo
    sistema_atual = ficha.get("sistema_amortizacao") if mesmo_tipo else None
    indexador_atual = ficha.get("indexador") if mesmo_tipo else None
    c1, c2 = st.columns(2)
    with c1:
        sistema = st.selectbox(
            "Amortização",
            sist_opts,
            index=_idx(sist_opts, sistema_atual or sistema_padrao_tipo(tipo)),
            format_func=lambda s: ROTULO_SISTEMA.get(s, s),
            key=_k(rev, f"{grupo}_sistema"),
        )
    with c2:
        indexador = st.selectbox(
            "Indexador",
            index_opts,
            index=_idx(index_opts, indexador_atual or indexador_padrao_tipo(tipo)),
            format_func=lambda s: ROTULO_INDEXADOR.get(s, s),
            key=_k(rev, f"{grupo}_indexador"),
        )
    return sistema, indexador


def _pagas_inicial(ficha: dict, automatico: bool) -> int | None:
    """Valor inicial do campo: o calculado para hoje, ou vazio (= automático)."""
    if ficha.get("parcelas_pagas") is not None or not automatico:
        hoje_calc = ficha.get("pagas_hoje")
        if hoje_calc is not None:
            return int(hoje_calc)
        return _int_ou_none(ficha.get("parcelas_pagas"))
    return None


def _resolver_pagas(ficha: dict, valor: int | None, inicial: int | None, hoje: date):
    """Mantém a referência antiga se o campo não mudou; senão grava hoje."""
    if valor == inicial and ficha.get("parcelas_pagas_em") is not None:
        return ficha.get("parcelas_pagas"), ficha.get("parcelas_pagas_em")
    if valor is None:
        return None, None
    return int(valor), hoje


def _resolver_saldo(ficha: dict, valor: float | None, inicial: float | None, hoje: date):
    if valor == inicial and ficha.get("saldo_em") is not None:
        return _float_ou_zero(ficha.get("saldo")), ficha.get("saldo_em")
    if not valor:
        return 0.0, None
    return float(valor), hoje


def _campos_parcelado(rev: int, ficha: dict, tipo: str, hoje: date) -> dict:
    st.markdown("**Copie do contrato (Quadro Resumo)**")
    st.caption(
        "No Nubank: 'Valor Total Financiado', a lista de vencimentos, 'Juros Mensal' e "
        "'CET Mensal'. O resto o app calcula."
    )
    c1, c2, c3, c4 = st.columns(4)
    with c1:
        vf = st.number_input(
            "Valor total financiado (R$)",
            min_value=0.0,
            step=100.0,
            value=_float_ou_none(ficha.get("valor_financiado")),
            key=_k(rev, "p_vf"),
            help="Valor liberado + IOF e tarifas. Opcional: permite conferir ou calcular os juros.",
        )
    with c2:
        totais = st.number_input(
            "Quantidade de parcelas",
            min_value=0,
            step=1,
            value=_int_ou_none(ficha.get("parcelas_totais")),
            key=_k(rev, "p_totais"),
        )
    with c3:
        parcela = st.number_input(
            "Valor da parcela (R$)",
            min_value=0.0,
            step=10.0,
            value=_float_ou_zero(ficha.get("parcela_mensal")),
            key=_k(rev, "p_parcela"),
        )
    with c4:
        primeira_ficha = ficha.get("data_primeira_parcela")
        if primeira_ficha is None and ficha.get("data_fim_prevista") and ficha.get("parcelas_totais"):
            fim = ficha["data_fim_prevista"]
            primeira_ficha = somar_meses(fim, -(int(ficha["parcelas_totais"]) - 1), fim.day)
        primeira = st.date_input(
            "Data da 1ª parcela",
            value=primeira_ficha,
            format="DD/MM/YYYY",
            key=_k(rev, "p_primeira"),
        )
    taxa_am, cet_am = _campo_taxa(rev, GRUPO_PARCELADO, ficha, _AO_MES)

    st.markdown("**Situação hoje**")
    c5, c6 = st.columns(2)
    pagas_ini = _pagas_inicial(ficha, automatico=True)
    with c5:
        pagas = st.number_input(
            "Parcelas já pagas (ajuste manual)",
            min_value=0,
            step=1,
            value=pagas_ini,
            key=_k(rev, "p_pagas"),
            placeholder="automático",
            help="Deixe vazio para o app contar pela data da 1ª parcela. Preencha só se "
            "adiantou ou atrasou alguma.",
        )
    saldo_ini = _float_ou_zero(ficha.get("saldo")) or None
    with c6:
        saldo = st.number_input(
            "Valor para quitar hoje (R$), opcional",
            min_value=0.0,
            step=10.0,
            value=saldo_ini,
            key=_k(rev, "p_saldo"),
            placeholder="o app calcula",
            help="No app do banco, na opção de quitar ou antecipar. Não use a soma das "
            "parcelas: ela inclui juros futuros.",
        )
        if saldo_ini and ficha.get("saldo_em"):
            st.caption(f"Informado em {ficha['saldo_em']:%d/%m/%Y}.")

    with st.expander("Mais opções (amortização, seguros)"):
        sistema, indexador = _sistema_indexador(rev, GRUPO_PARCELADO, ficha, tipo)
        seguros = st.number_input(
            "Seguros e taxas na parcela (R$/mês)",
            min_value=0.0,
            step=5.0,
            value=_float_ou_none(ficha.get("seguros_mensais")),
            key=_k(rev, "p_seguros"),
            help="Parte da parcela que não é juros nem amortização (ex.: seguro prestamista).",
        )

    pagas_val, pagas_em = _resolver_pagas(ficha, _int_ou_none(pagas), pagas_ini, hoje)
    saldo_val, saldo_em = _resolver_saldo(ficha, _float_ou_none(saldo), saldo_ini, hoje)
    return {
        "valor_financiado": _float_ou_none(vf) or None,
        "parcelas_totais": int(totais) if totais else None,
        "parcela_mensal": float(parcela or 0),
        "data_primeira_parcela": primeira,
        "dia_vencimento": primeira.day if primeira else ficha.get("dia_vencimento"),
        "taxa_juros_am": taxa_am,
        "cet_am": cet_am,
        "parcelas_pagas": pagas_val,
        "parcelas_pagas_em": pagas_em,
        "saldo": saldo_val,
        "saldo_em": saldo_em,
        "sistema_amortizacao": sistema,
        "indexador": indexador,
        "seguros_mensais": _float_ou_none(seguros) or None,
    }


def _campos_imovel(rev: int, ficha: dict, tipo: str, hoje: date) -> dict:
    st.markdown("**Copie do extrato do financiamento**")
    st.caption(
        "Saldo devedor, parcelas e encargos estão no extrato anual ou no app do banco "
        "(na Caixa: 'Acompanhar contrato')."
    )
    c1, c2, c3 = st.columns(3)
    saldo_ini = _float_ou_zero(ficha.get("saldo")) or None
    with c1:
        saldo = st.number_input(
            "Saldo devedor (R$)",
            min_value=0.0,
            step=100.0,
            value=saldo_ini,
            key=_k(rev, "i_saldo"),
        )
    with c2:
        saldo_em_ficha = ficha.get("saldo_em") or hoje
        data_extrato = st.date_input(
            "Data do saldo (extrato)",
            value=saldo_em_ficha,
            format="DD/MM/YYYY",
            key=_k(rev, "i_saldo_em"),
        )
    with c3:
        parcela = st.number_input(
            "Parcela atual (R$)",
            min_value=0.0,
            step=10.0,
            value=_float_ou_zero(ficha.get("parcela_mensal")),
            key=_k(rev, "i_parcela"),
            help="O valor total que você paga hoje, com seguros e taxas.",
        )
    c4, c5, c6 = st.columns(3)
    with c4:
        totais = st.number_input(
            "Prazo total (parcelas)",
            min_value=0,
            step=1,
            value=_int_ou_none(ficha.get("parcelas_totais")),
            key=_k(rev, "i_totais"),
        )
    pagas_ini = _pagas_inicial(ficha, automatico=False)
    with c5:
        pagas = st.number_input(
            "Parcelas já pagas",
            min_value=0,
            step=1,
            value=pagas_ini,
            key=_k(rev, "i_pagas"),
            help="Hoje. Avança sozinho a cada vencimento.",
        )
    with c6:
        dia = st.number_input(
            "Dia do vencimento",
            min_value=1,
            max_value=31,
            value=_int_ou_none(ficha.get("dia_vencimento")),
            key=_k(rev, "i_dia"),
        )
    taxa_am, cet_am = _campo_taxa(rev, GRUPO_IMOVEL, ficha, _AO_ANO)
    c7, c8 = st.columns(2)
    with c7:
        seguros = st.number_input(
            "Seguros e taxas na parcela (R$/mês)",
            min_value=0.0,
            step=5.0,
            value=_float_ou_none(ficha.get("seguros_mensais")),
            key=_k(rev, "i_seguros"),
            help="Seguro MIP + seguro DFI + taxa de administração. Não reduzem o saldo.",
        )
    with c8:
        st.empty()
    sistema, indexador = _sistema_indexador(rev, GRUPO_IMOVEL, ficha, tipo)

    pagas_val, pagas_em = _resolver_pagas(ficha, _int_ou_none(pagas), pagas_ini, hoje)
    saldo_num = _float_ou_none(saldo)
    if saldo_num == saldo_ini and data_extrato == ficha.get("saldo_em"):
        saldo_val, saldo_em = _float_ou_zero(ficha.get("saldo")), ficha.get("saldo_em")
    else:
        saldo_val, saldo_em = (float(saldo_num), data_extrato) if saldo_num else (0.0, None)
    return {
        "valor_financiado": ficha.get("valor_financiado"),
        "parcelas_totais": int(totais) if totais else None,
        "parcela_mensal": float(parcela or 0),
        "data_primeira_parcela": ficha.get("data_primeira_parcela"),
        "dia_vencimento": int(dia) if dia else None,
        "taxa_juros_am": taxa_am,
        "cet_am": cet_am,
        "parcelas_pagas": pagas_val,
        "parcelas_pagas_em": pagas_em,
        "saldo": saldo_val,
        "saldo_em": saldo_em,
        "sistema_amortizacao": sistema,
        "indexador": indexador,
        "seguros_mensais": _float_ou_none(seguros) or None,
    }


def _campos_rotativo(rev: int, ficha: dict, hoje: date) -> dict:
    st.markdown("**Da fatura ou do extrato**")
    c1, c2, c3 = st.columns(3)
    saldo_ini = _float_ou_zero(ficha.get("saldo")) or None
    with c1:
        saldo = st.number_input(
            "Saldo devedor hoje (R$)",
            min_value=0.0,
            step=50.0,
            value=saldo_ini,
            key=_k(rev, "r_saldo"),
        )
        if saldo_ini and ficha.get("saldo_em"):
            st.caption(f"Informado em {ficha['saldo_em']:%d/%m/%Y}.")
    with c2:
        parcela = st.number_input(
            "Quanto vai pagar por mês (R$)",
            min_value=0.0,
            step=50.0,
            value=_float_ou_zero(ficha.get("parcela_mensal")),
            key=_k(rev, "r_parcela"),
        )
    with c3:
        dia = st.number_input(
            "Dia do vencimento",
            min_value=1,
            max_value=31,
            value=_int_ou_none(ficha.get("dia_vencimento")),
            key=_k(rev, "r_dia"),
        )
    taxa_am, cet_am = _campo_taxa(rev, GRUPO_ROTATIVO, ficha, _AO_MES)
    saldo_val, saldo_em = _resolver_saldo(ficha, _float_ou_none(saldo), saldo_ini, hoje)
    return {
        "valor_financiado": None,
        "parcelas_totais": None,
        "parcela_mensal": float(parcela or 0),
        "data_primeira_parcela": None,
        "dia_vencimento": int(dia) if dia else None,
        "taxa_juros_am": taxa_am,
        "cet_am": cet_am,
        "parcelas_pagas": None,
        "parcelas_pagas_em": None,
        "saldo": saldo_val,
        "saldo_em": saldo_em,
        "sistema_amortizacao": "rotativo",
        "indexador": "pre",
        "seguros_mensais": None,
    }


def _dados_para_calculo(campos: dict, nome: str, data_fim: date | None) -> DadosDivida:
    return DadosDivida(
        nome=nome,
        sistema=str(campos["sistema_amortizacao"] or "price"),
        parcela=float(campos["parcela_mensal"] or 0),
        totais=campos["parcelas_totais"],
        pagas=campos["parcelas_pagas"],
        pagas_em=campos["parcelas_pagas_em"],
        primeira=campos["data_primeira_parcela"],
        fim=data_fim if campos["data_primeira_parcela"] is None else None,
        dia=campos["dia_vencimento"],
        taxa_am=float(campos["taxa_juros_am"] or 0),
        cet_am=campos["cet_am"],
        valor_financiado=campos["valor_financiado"],
        saldo_informado=float(campos["saldo"] or 0),
        saldo_em=campos["saldo_em"],
        seguros=float(campos["seguros_mensais"] or 0),
    )


def _preview(sit: SituacaoDivida, campos: dict) -> None:
    if float(campos["parcela_mensal"] or 0) <= 0:
        st.caption("Preencha a parcela para ver o resumo.")
        return
    partes: list[str] = []
    r = sit.parcelas_restantes
    totais = campos["parcelas_totais"]
    if r is not None and totais:
        if r > 0 and sit.proximo_vencimento is not None:
            partes.append(
                f"**{sit.parcelas_pagas} de {totais} pagas.** Faltam **{r}** "
                f"({mes_ano(sit.proximo_vencimento)} a {mes_ano(sit.termina_em)})."
            )
        elif r > 0:
            partes.append(
                f"**{sit.parcelas_pagas} de {totais} pagas.** Faltam **{r}**. Informe a data "
                "da 1ª parcela para o app contar as pagas sozinho."
            )
        else:
            partes.append(f"**Todas as {totais} parcelas venceram.**")
    elif sit.prazo_meses:
        partes.append(
            f"Pagando {formatar_brl(float(campos['parcela_mensal']))} por mês, termina em "
            f"**{mes_ano(sit.termina_em)}** ({_meses_em_texto(sit.prazo_meses)})."
        )
    if sit.falta_pagar is not None:
        partes.append(f"Falta pagar **{formatar_brl(sit.falta_pagar)}**.")
    aprox = "≈ " if sit.fonte_saldo == FONTE_CALCULADO else ""
    partes.append(f"Para quitar hoje: **{aprox}{formatar_brl(sit.saldo)}**.")
    if sit.juros_futuros:
        partes.append(
            f"Quitando hoje, você deixa de pagar {aprox}{formatar_brl(sit.juros_futuros)} de juros."
        )
    taxa = f"Juros {_pct(sit.taxa_am, 2)} a.m. ({_pct(anual_de_mensal(sit.taxa_am), 1)} a.a.)"
    if campos["cet_am"]:
        taxa += f", CET {_pct(sit.taxa_prioridade_am, 2)} a.m"
    taxa += "."
    partes.append(taxa)
    st.info(_md(" ".join(partes)))
    for a in sit.alertas:
        if a.codigo in ALERTAS_BLOQUEANTES:
            st.error(_md(a.texto))
        else:
            st.warning(_md(a.texto))


def _form_divida(enr: pd.DataFrame, credores_cadastrados: list[str] | None = None) -> None:
    hoje = date.today()
    ids_por_rotulo: dict[str, int | None] = {_NOVA: None}
    for _, row in enr.iterrows():
        ids_por_rotulo[_rotulo_editar(str(row["nome"]), int(row["id"]))] = int(row["id"])

    if "divida_editar_next" in st.session_state:
        nxt = st.session_state.pop("divida_editar_next")
        if nxt in ids_por_rotulo:
            st.session_state["divida_editar"] = nxt
    escolha = st.selectbox("Editar", list(ids_por_rotulo.keys()), key="divida_editar")
    divida_id = ids_por_rotulo[escolha]
    atual = None
    if divida_id is not None and not enr.empty:
        match = enr[enr["id"] == divida_id]
        if not match.empty:
            atual = match.iloc[0]

    prefill = st.session_state.pop("divida_prefill", None)
    if prefill:
        _carregar_ficha(prefill)
        st.session_state[_FONTE_FORM] = f"prefill:{prefill.get('nome')}"
        st.info(
            _md(
                f"Ficha preenchida a partir de **{prefill.get('nome')}**. "
                "Complete com os dados do contrato ou do extrato."
            )
        )
    else:
        fonte = f"id:{divida_id}" if divida_id is not None else "nova"
        if st.session_state.get(_FONTE_FORM) != fonte:
            _carregar_ficha(_row_para_ficha(atual) if atual is not None else _defaults_ficha())
            st.session_state[_FONTE_FORM] = fonte

    ficha = st.session_state.get("_divida_ficha", _defaults_ficha())
    rev = int(st.session_state.get("divida_form_rev", 0))
    tipos = _tipos_ordenados()
    pessoas = [_SEM_PESSOA, *_pessoas()]
    categorias = [_SEM_CATEGORIA, *_categorias_despesa()]
    status_opts = sorted(STATUS_DIVIDA)

    nome = st.text_input(
        "Nome",
        value=str(ficha["nome"]),
        placeholder="Empréstimo Nubank",
        key=_k(rev, "nome"),
    )
    c1, c2, c3 = st.columns(3)
    with c1:
        tipo = st.selectbox(
            "Tipo",
            tipos,
            index=_idx(tipos, str(ficha["tipo"])),
            format_func=rotulo_tipo_divida,
            key=_k(rev, "tipo"),
        )
    with c2:
        credor_atual = str(ficha["credor"] or "").strip()
        opcoes_credor = _opcoes_credor(credores_cadastrados or [], credor_atual)
        credor = (
            st.selectbox(
                "Credor / banco",
                opcoes_credor,
                index=opcoes_credor.index(credor_atual) if credor_atual else None,
                placeholder="Escolha ou digite o nome",
                accept_new_options=True,
                key=_k(rev, "credor"),
                help="Escolha da lista ou digite outro nome e aperte Enter.",
            )
            or ""
        )
    with c3:
        status = st.selectbox(
            "Status",
            status_opts,
            index=_idx(status_opts, str(ficha["status"])),
            format_func=lambda s: ROTULO_STATUS.get(s, s),
            key=_k(rev, "status"),
        )

    grupo = grupo_do_tipo(tipo)
    if grupo == GRUPO_IMOVEL:
        campos = _campos_imovel(rev, ficha, tipo, hoje)
    elif grupo == GRUPO_ROTATIVO:
        campos = _campos_rotativo(rev, ficha, hoje)
    else:
        campos = _campos_parcelado(rev, ficha, tipo, hoje)

    c4, c5 = st.columns(2)
    with c4:
        pessoa = st.selectbox(
            "Titular", pessoas, index=_idx(pessoas, str(ficha["pessoa"])), key=_k(rev, "pessoa")
        )
    with c5:
        categoria = st.selectbox(
            "Categoria de gasto",
            categorias,
            index=_idx(categorias, str(ficha["categoria"])),
            help="Opcional: amarra a ficha à categoria dos lançamentos.",
            key=_k(rev, "categoria"),
        )
    observacao = st.text_area(
        "Observação", value=str(ficha["observacao"]), height=80, key=_k(rev, "obs")
    )

    dados = _dados_para_calculo(campos, nome, ficha.get("data_fim_prevista"))
    sit = situacao_divida(dados, hoje)
    st.markdown("**Resumo**")
    _preview(sit, campos)

    salvar = st.button(
        "Salvar dívida",
        type="primary",
        disabled=sit.bloqueia_salvar,
        key=_k(rev, "salvar"),
        help="Corrija o saldo indicado acima para salvar." if sit.bloqueia_salvar else None,
    )

    if salvar:
        if not nome.strip():
            st.error("Informe um nome.")
            return
        if float(campos["parcela_mensal"] or 0) <= 0:
            st.error("Informe o valor da parcela (ou quanto vai pagar por mês).")
            return
        if grupo == GRUPO_ROTATIVO and not campos["saldo"]:
            st.error("Informe o saldo devedor de hoje.")
            return
        data_fim = ficha.get("data_fim_prevista")
        if sit.parcelas_restantes is not None and sit.termina_em is not None:
            data_fim = sit.termina_em
        did = salvar_divida(
            divida_id=divida_id,
            nome=nome,
            tipo=tipo,
            credor=credor,
            status=status,
            saldo=float(campos["saldo"] or 0),
            saldo_em=campos["saldo_em"],
            taxa_juros_aa=anual_de_mensal(float(campos["taxa_juros_am"] or 0)),
            taxa_juros_am=float(campos["taxa_juros_am"] or 0) or None,
            cet_am=campos["cet_am"],
            indexador=campos["indexador"],
            sistema_amortizacao=campos["sistema_amortizacao"],
            parcela_mensal=float(campos["parcela_mensal"]),
            parcelas_totais=campos["parcelas_totais"],
            parcelas_pagas=campos["parcelas_pagas"],
            parcelas_pagas_em=campos["parcelas_pagas_em"],
            dia_vencimento=campos["dia_vencimento"],
            data_primeira_parcela=campos["data_primeira_parcela"],
            data_contratacao=ficha.get("data_contratacao"),
            data_fim_prevista=data_fim,
            valor_financiado=campos["valor_financiado"],
            seguros_mensais=campos["seguros_mensais"],
            pessoa_id=_pessoa_id(pessoa),
            categoria_id=_categoria_id(categoria),
            observacao=observacao,
        )
        invalidar_cache()
        if did is not None:
            st.session_state["divida_editar_next"] = _rotulo_editar(nome.strip(), did)
        st.session_state.pop(_FONTE_FORM, None)
        st.toast("Dívida salva.")
        st.rerun()

    if divida_id is not None:
        col_q, col_x = st.columns(2)
        with col_q:
            if st.button("Marcar como quitada", key=f"quit_{divida_id}"):
                marcar_divida_quitada(divida_id)
                invalidar_cache()
                st.session_state["divida_editar_next"] = _NOVA
                st.session_state.pop(_FONTE_FORM, None)
                st.rerun()
        with col_x:
            if st.button("Excluir cadastro", key=f"del_{divida_id}"):
                excluir_divida(divida_id)
                invalidar_cache()
                st.session_state["divida_editar_next"] = _NOVA
                st.session_state.pop(_FONTE_FORM, None)
                st.rerun()


# --------------------------------------------------------------------------
# Sugestões dos lançamentos
# --------------------------------------------------------------------------


def _botao_preencher(row, chave: str) -> None:
    if st.button("Preencher", key=chave):
        st.session_state["divida_prefill"] = {
            "nome": row["nome"],
            "tipo": row["tipo"],
            "credor": row.get("credor") or "",
            "status": STATUS_DIVIDA_ATIVA,
            "saldo": 0.0,
            "taxa_juros_am": 0.0,
            "parcela_mensal": float(row["parcela_sugerida"]),
            "indexador": row.get("indexador") or "pre",
            "sistema_amortizacao": row.get("sistema_amortizacao") or "price",
            "pessoa": _SEM_PESSOA,
            "categoria": row["categoria"] or _SEM_CATEGORIA,
        }
        st.session_state["divida_editar_next"] = _NOVA
        st.rerun()


def _bloco_sugestao(row, prefixo: str, i: int) -> None:
    cols = st.columns([3, 2, 1])
    cols[0].markdown(
        _md(f"**{row['nome']}** · {rotulo_tipo_divida(row['tipo'])} ({int(row['meses'])} meses)")
    )
    cols[1].caption(f"Parcela média {formatar_brl_md(float(row['parcela_sugerida']))}")
    with cols[2]:
        _botao_preencher(row, f"{prefixo}_{i}_{str(row['nome'])[:20]}")


def _sugestoes(lancamentos: pd.DataFrame, dividas: pd.DataFrame) -> None:
    sug = sugerir_a_partir_de_recorrentes(lancamentos, dividas)
    if sug.empty:
        return
    contratos = sug[sug["tipo_recorrente"] != "fatura_cartao"]
    faturas = sug[sug["tipo_recorrente"] == "fatura_cartao"]

    if not contratos.empty:
        st.subheader("Detectado nos lançamentos")
        st.caption(
            "Financiamentos e empréstimos ainda sem ficha. "
            "A parcela vem da média mensal; o resto você copia do contrato."
        )
        for i, (_, row) in enumerate(contratos.iterrows()):
            _bloco_sugestao(row, "sug", i)

    if not faturas.empty:
        with st.expander("Faturas de cartão (só cadastre se o rotativo for dívida)"):
            st.caption(
                "Fatura paga todo mês não é estoque — é fluxo. "
                "Cadastre só se houver saldo rotativo, parcelamento longo ou atraso."
            )
            for i, (_, row) in enumerate(faturas.iterrows()):
                _bloco_sugestao(row, "sug_fat", i)


# --------------------------------------------------------------------------
# Destruidor
# --------------------------------------------------------------------------


def _renda_media_mensal(lancamentos: pd.DataFrame | None) -> float:
    """Renda média dos meses já realizados — sem estornos, empréstimos
    recebidos nem meses previstos (que inflavam a capacidade de pagar)."""
    return renda_media_mensal(lancamentos)


def _quando(hoje: date, meses: int) -> str:
    return mes_ano(somar_meses(hoje, meses)) if meses > 0 else "—"


def _grafico_saldo(resultados: dict[str, ResultadoEstrategia], hoje: date) -> None:
    linhas = []
    for chave, r in resultados.items():
        for m, saldo in enumerate(r.serie_saldo):
            linhas.append(
                {
                    "mês": somar_meses(hoje, m),
                    "saldo": saldo,
                    "estratégia": ROTULO_ESTRATEGIA[chave],
                }
            )
    if not linhas:
        return
    fig = px.line(
        pd.DataFrame(linhas),
        x="mês",
        y="saldo",
        color="estratégia",
        labels={"mês": "", "saldo": "Saldo devedor total (R$)", "estratégia": ""},
        title="Saldo devedor total mês a mês",
        color_discrete_map={
            "Avalanche": "#c0392b",
            "Snowball": "#2e86de",
            "Só o mínimo": "#95a5a6",
        },
    )
    fig.update_layout(height=340, legend={"orientation": "h", "y": -0.15})
    st.plotly_chart(fig, width="stretch")


def _ordem_de_ataque(ativas: pd.DataFrame, estrategia: str) -> None:
    st.subheader("Para onde vai o dinheiro a mais")
    if estrategia == ESTRATEGIA_MINIMO:
        st.caption("Sem ataque: cada dívida segue só com a própria parcela até o fim.")
        return
    vivas = ativas[ativas["saldo_atual"] > 0.01]
    if estrategia == ESTRATEGIA_SNOWBALL:
        ordenadas = vivas.sort_values(["saldo_atual", "taxa_prioridade_am"], ascending=[True, False])
        st.caption("Snowball: a menor dívida primeiro, para ver dívidas sumindo mais cedo.")
    else:
        ordenadas = _ordenar_por_prioridade(vivas)
        st.caption("Avalanche: a dívida mais cara primeiro (maior custo ao mês).")
    for i, (_, row) in enumerate(ordenadas.iterrows(), start=1):
        custo = float(row["taxa_prioridade_am"])
        detalhe = (
            f"saldo {formatar_brl(float(row['saldo_atual']))}, custo {_pct(custo, 2)} a.m."
            if estrategia == ESTRATEGIA_SNOWBALL
            else f"custo {_pct(custo, 2)} a.m., saldo {formatar_brl(float(row['saldo_atual']))}"
        )
        st.markdown(_md(f"**{i}.** {row['nome']} · {detalhe}"))


def _tabela_quitacoes(escolhida: ResultadoEstrategia, hoje: date) -> None:
    crono = cronograma_eventos(escolhida)
    if crono.empty:
        return
    st.subheader("Quando cada dívida termina")
    tab = pd.DataFrame(
        {
            "Termina em": crono["mês"].map(lambda m: _quando(hoje, int(m))),
            "Dívida": crono["dívida"],
            "Juros pagos nela": _serie_brl(crono["juros da dívida"]),
            "Total pago nela": _serie_brl(crono["total pago na dívida"]),
            "Juros de todas até aqui": _serie_brl(crono["juros acumulados"]),
        }
    )
    st.dataframe(
        tab,
        hide_index=True,
        width="stretch",
        column_config={
            "Juros pagos nela": st.column_config.TextColumn(
                alignment="right", help="Juros cobrados só nesta dívida, de hoje até ela zerar."
            ),
            "Total pago nela": st.column_config.TextColumn(
                alignment="right",
                help="Parcelas + dinheiro extra + seguros que foram para esta dívida.",
            ),
            "Juros de todas até aqui": st.column_config.TextColumn(
                alignment="right", help="Juros somados de todas as dívidas até este mês."
            ),
        },
    )


def _tabela_cenarios(
    ativas: pd.DataFrame,
    extra: float,
    estrategia: str,
    mini: ResultadoEstrategia,
    hoje: date,
) -> None:
    st.subheader("E se o extra for outro valor?")
    extras = sorted({*EXTRAS_CENARIO, float(extra)})
    cenario = cenarios_extra(ativas, extras, estrategia=estrategia)
    linhas = [
        {
            "Cenário": "Só o mínimo (sem redirecionar)",
            "Termina em": _quando(hoje, mini.meses) if mini.viavel else "não quita",
            "Prazo": _meses_em_texto(mini.meses) if mini.viavel else "não quita",
            "Juros totais": formatar_brl(mini.juros_totais),
            "Economia vs mínimo": "—",
        }
    ]
    for _, row in cenario.iterrows():
        valor = float(row["extra"])
        rotulo = (
            "R$ 0 extra (só redirecionando parcelas quitadas)"
            if valor == 0
            else f"{formatar_brl(valor)} extra por mês"
        )
        meses = _int_ou_none(row["meses"])
        economia = mini.juros_totais - float(row["juros"]) if mini.viavel else None
        linhas.append(
            {
                "Cenário": rotulo,
                "Termina em": _quando(hoje, meses) if meses else "não quita",
                "Prazo": _meses_em_texto(meses) if meses else "não quita",
                "Juros totais": formatar_brl(float(row["juros"])),
                "Economia vs mínimo": formatar_brl(max(economia, 0)) if economia is not None else "—",
            }
        )
    st.dataframe(
        pd.DataFrame(linhas),
        hide_index=True,
        width="stretch",
        column_config={
            "Juros totais": _COLUNA_BRL,
            "Economia vs mínimo": _COLUNA_BRL,
        },
    )
    st.caption(
        f"Estratégia: {ROTULO_ESTRATEGIA[estrategia]}. Juros efetivos ao mês do contrato. "
        "SAC usa amortização fixa (parcela caindo). Seguros e taxas da parcela não contam "
        "como juros. Pós-fixadas (CDI/TR/IPCA) não projetam variação do indexador."
    )


def _aba_destruidor(ativas: pd.DataFrame, lancamentos: pd.DataFrame | None) -> None:
    hoje = date.today()
    if ativas.empty:
        st.info("Cadastre pelo menos uma dívida ativa para simular a quitação.")
        return
    if (ativas["saldo_atual"] <= 0).all():
        st.info("Complete as fichas (parcelas e juros, ou saldo) para o Destruidor calcular.")
        return

    extra = st.number_input(
        "Quanto consegue pagar a mais por mês (R$)",
        min_value=0.0,
        step=50.0,
        key="divida_extra_mensal",
        help="Além da soma das parcelas. Esse extra vai para a dívida-alvo da estratégia.",
    )

    renda = _renda_media_mensal(lancamentos)
    parcela_total = float(ativas["parcela_mensal"].sum())
    if renda > 0:
        razao = (parcela_total + extra) / renda
        st.caption(
            f"Parcelas + extra = {formatar_brl_md(parcela_total + extra)} "
            f"({_pct(razao * 100, 0)} da renda média {formatar_brl_md(renda)})."
        )

    resultados = comparar_estrategias(ativas, extra_mensal=extra)
    ava = resultados[ESTRATEGIA_AVALANCHE]
    sno = resultados[ESTRATEGIA_SNOWBALL]
    mini = resultados[ESTRATEGIA_MINIMO]

    recomendada = ESTRATEGIA_AVALANCHE
    if sno.viavel and ava.viavel and sno.juros_totais + 1 < ava.juros_totais:
        recomendada = ESTRATEGIA_SNOWBALL

    def bloco(r: ResultadoEstrategia, titulo: str) -> None:
        st.markdown(titulo)
        st.metric("Termina em", _quando(hoje, r.meses) if r.viavel else "não quita")
        st.caption(
            _md(
                f"{_meses_em_texto(r.meses) if r.viavel else 'não quita'} · "
                f"juros totais {formatar_brl(r.juros_totais)}"
            )
        )

    c1, c2, c3 = st.columns(3)
    with c1:
        bloco(mini, "**Só o mínimo**: cada parcela até o fim, sem redirecionar")
    with c2:
        bloco(ava, "**Avalanche**: a mais cara primeiro")
        if recomendada == ESTRATEGIA_AVALANCHE and ava.viavel:
            st.success("Recomendada: menos juros no total.")
    with c3:
        bloco(sno, "**Snowball**: a menor primeiro")
        if recomendada == ESTRATEGIA_SNOWBALL:
            st.success("Recomendada neste recorte.")

    if ava.meses == sno.meses and abs(ava.juros_totais - sno.juros_totais) < 1:
        st.caption(
            "Aqui avalanche e snowball dão o mesmo resultado: as dívidas mais caras "
            "também são as de menor saldo."
        )
    st.caption(
        _md(
            "Avalanche e snowball, mesmo sem extra, pegam a parcela de cada dívida quitada e "
            "passam para a próxima: você continua pagando "
            f"{formatar_brl(parcela_total + extra)} por mês até zerar tudo. "
            "A diferença para o mínimo vem disso."
        )
    )

    _grafico_saldo(resultados, hoje)

    if "divida_ver_estrategia" not in st.session_state:
        st.session_state["divida_ver_estrategia"] = recomendada
    ver = st.radio(
        "Ver detalhes de",
        list(ROTULO_ESTRATEGIA.keys()),
        format_func=lambda k: ROTULO_ESTRATEGIA[k],
        horizontal=True,
        key="divida_ver_estrategia",
    )
    escolhida = resultados[ver]
    if escolhida.aviso:
        st.warning(_md(escolhida.aviso))
    if not escolhida.viavel:
        st.error(
            _md(
                f"Com esse extra a dívida não zera em 50 anos "
                f"(resta {formatar_brl(escolhida.saldo_remanescente)})."
            )
        )
    else:
        if mini.viavel and ver != ESTRATEGIA_MINIMO:
            g1, g2 = st.columns(2)
            g1.metric(
                "Juros a menos vs só o mínimo",
                formatar_brl(max(mini.juros_totais - escolhida.juros_totais, 0)),
            )
            g2.metric(
                "Tempo a menos vs só o mínimo",
                _meses_em_texto(max(mini.meses - escolhida.meses, 0)),
            )
        _ordem_de_ataque(ativas, ver)
        _tabela_quitacoes(escolhida, hoje)

    estrategia_cenario = ver if ver != ESTRATEGIA_MINIMO else ESTRATEGIA_AVALANCHE
    _tabela_cenarios(ativas, extra, estrategia_cenario, mini, hoje)


# --------------------------------------------------------------------------
# Página
# --------------------------------------------------------------------------


def render() -> None:
    st.title("Dívidas")
    st.caption(
        "Cadastre cada dívida com os dados do contrato. O app calcula quanto já foi pago, "
        "quanto falta, o saldo para quitar hoje e qual atacar primeiro."
    )

    df = listar_dividas_df(incluir_quitadas=True)
    enr = enriquecer_dividas(df) if not df.empty else df
    if enr.empty:
        ativas, quitadas = enr, enr
    else:
        ativas = enr[enr["status"] != "quitada"]
        quitadas = enr[enr["status"] == "quitada"]
    _kpis(resumo_estoque(ativas))
    st.divider()

    lanc = carregar_lancamentos()
    aba_cad, aba_des = st.tabs(["Cadastro", "Destruidor"])
    with aba_cad:
        _tabela_cadastro(ativas)
        st.divider()
        st.subheader("Ficha")
        credores = (
            sorted({str(c).strip() for c in df["credor"] if str(c or "").strip()})
            if not df.empty and "credor" in df.columns
            else []
        )
        _form_divida(ativas, credores)
        st.divider()
        if lanc is not None and not lanc.empty:
            _sugestoes(lanc, df)
        if not quitadas.empty:
            with st.expander("Quitadas"):
                _tabela_quitadas(quitadas)

    with aba_des:
        _aba_destruidor(ativas, lanc)


render()
