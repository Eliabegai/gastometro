"""Testes do estoque de dívidas e do destruidor (avalanche / snowball)."""

from __future__ import annotations

from datetime import date

import pandas as pd

from analytics.dividas import (
    ALERTA_SALDO_DIVERGE,
    ALERTA_SALDO_MAIOR,
    ALERTA_SALDO_SOMA,
    ALERTA_TAXA_CALCULADA,
    ALERTA_TAXA_DIVERGE,
    ESTRATEGIA_AVALANCHE,
    ESTRATEGIA_MINIMO,
    ESTRATEGIA_SNOWBALL,
    FONTE_BANCO,
    FONTE_CALCULADO,
    DadosDivida,
    anual_de_mensal,
    cenarios_extra,
    comparar_estrategias,
    credor_do_nome,
    enriquecer_dividas,
    indexador_padrao_tipo,
    mensal_de_anual,
    prazo_price_meses,
    resumo_estoque,
    rotulo_tipo_divida,
    simular_estrategia,
    sistema_padrao_tipo,
    situacao_divida,
    somar_meses,
    sugerir_a_partir_de_recorrentes,
    taxa_implicita_price,
)
from db.models import TIPO_DIVIDA_IMOVEL, TIPO_DIVIDA_PESSOAL, TIPO_DIVIDA_VEICULO


def _df(registros: list[dict]) -> pd.DataFrame:
    base = {
        "status": "ativa",
        "taxa_juros_aa": 0.0,
        "parcela_mensal": 100.0,
        "tipo": TIPO_DIVIDA_PESSOAL,
        "id": 1,
    }
    linhas = []
    for i, r in enumerate(registros, start=1):
        row = {**base, "id": i, **r}
        linhas.append(row)
    return pd.DataFrame(linhas)


def test_resumo_estoque_pondera_taxa_pelo_saldo():
    df = _df(
        [
            {"nome": "A", "saldo": 1000, "taxa_juros_aa": 10, "parcela_mensal": 50},
            {"nome": "B", "saldo": 3000, "taxa_juros_aa": 20, "parcela_mensal": 150},
        ]
    )
    resumo = resumo_estoque(df)
    assert resumo["qtde"] == 2
    assert resumo["saldo"] == 4000
    assert resumo["parcela"] == 200
    esperado = (1000 * mensal_de_anual(10) + 3000 * mensal_de_anual(20)) / 4000
    assert abs(resumo["taxa_media"] - esperado) < 1e-9


def test_avalanche_quita_maior_juros_primeiro():
    df = _df(
        [
            {
                "nome": "Caro",
                "saldo": 5000,
                "taxa_juros_aa": 24,
                "parcela_mensal": 50,
            },
            {
                "nome": "Barato",
                "saldo": 800,
                "taxa_juros_aa": 8,
                "parcela_mensal": 20,
            },
        ]
    )
    avalanche = simular_estrategia(df, extra_mensal=150, estrategia=ESTRATEGIA_AVALANCHE)
    snowball = simular_estrategia(df, extra_mensal=150, estrategia=ESTRATEGIA_SNOWBALL)
    assert avalanche.viavel
    assert snowball.viavel
    assert avalanche.ordem[0] == "Caro"
    assert snowball.ordem[0] == "Barato"
    assert avalanche.juros_totais <= snowball.juros_totais + 0.05


def test_extra_encurta_o_prazo():
    df = _df(
        [
            {
                "nome": "Empréstimo",
                "saldo": 2000,
                "taxa_juros_aa": 12,
                "parcela_mensal": 80,
            }
        ]
    )
    so_parcela = simular_estrategia(df, extra_mensal=0, estrategia=ESTRATEGIA_AVALANCHE)
    com_extra = simular_estrategia(df, extra_mensal=80, estrategia=ESTRATEGIA_AVALANCHE)
    assert com_extra.meses < so_parcela.meses
    assert com_extra.juros_totais < so_parcela.juros_totais


def test_comparar_estrategias_tem_tres_cenarios():
    df = _df(
        [
            {"nome": "A", "saldo": 1000, "taxa_juros_aa": 15, "parcela_mensal": 60},
            {"nome": "B", "saldo": 400, "taxa_juros_aa": 5, "parcela_mensal": 40},
        ]
    )
    cmp_ = comparar_estrategias(df, extra_mensal=50)
    assert set(cmp_) == {"avalanche", "snowball", "minimo"}
    assert cmp_["avalanche"].viavel
    assert cmp_["minimo"].meses >= cmp_["avalanche"].meses


def test_sugerir_recorrentes_ignora_ja_cadastradas():
    lanc = pd.DataFrame(
        [
            {
                "descricao": "Financiamento Casa - Caixa",
                "valor": 1500,
                "referencia_mes": f"2025-{m:02d}",
                "categoria": "Financiamento Casa",
                "conta": "Conta",
                "tipo": "despesa",
                "parcela": "",
            }
            for m in range(1, 5)
        ]
    )
    vazias = pd.DataFrame()
    sug = sugerir_a_partir_de_recorrentes(lanc, vazias)
    assert not sug.empty
    assert sug.iloc[0]["tipo"] == TIPO_DIVIDA_IMOVEL
    assert sug.iloc[0]["credor"] == "Caixa"
    assert sug.iloc[0]["sistema_amortizacao"] == "sac"

    ja = pd.DataFrame([{"nome": sug.iloc[0]["nome"]}])
    assert sugerir_a_partir_de_recorrentes(lanc, ja).empty


def test_rotulo_tipo_conhecido():
    assert "imóvel" in rotulo_tipo_divida(TIPO_DIVIDA_IMOVEL).lower()
    assert "veículo" in rotulo_tipo_divida(TIPO_DIVIDA_VEICULO).lower()


def test_credor_e_defaults_por_tipo():
    assert credor_do_nome("Financiamento Casa - Caixa") == "Caixa"
    assert credor_do_nome("Empréstimo Nubank (parcela)") == ""
    assert sistema_padrao_tipo(TIPO_DIVIDA_IMOVEL) == "sac"
    assert sistema_padrao_tipo(TIPO_DIVIDA_VEICULO) == "price"
    assert sistema_padrao_tipo("cartao_credito") == "rotativo"
    assert indexador_padrao_tipo(TIPO_DIVIDA_IMOVEL) == "tr"
    assert indexador_padrao_tipo(TIPO_DIVIDA_PESSOAL) == "pre"


def test_prazo_price_meses():
    assert prazo_price_meses(1000, 0, 100) == 10
    assert prazo_price_meses(0, 12, 100) == 0
    assert prazo_price_meses(1000, 12, 1) is None
    n = prazo_price_meses(1000, 12, 100)
    assert n is not None and n >= 10


def test_cenarios_extra_encurta_com_mais_pagamento():
    df = _df(
        [
            {
                "nome": "Empréstimo",
                "saldo": 2000,
                "taxa_juros_aa": 12,
                "parcela_mensal": 80,
            }
        ]
    )
    cenario = cenarios_extra(df, [0, 80, 80], estrategia=ESTRATEGIA_AVALANCHE)
    assert len(cenario) == 2
    zero = cenario[cenario["extra"] == 0].iloc[0]
    extra = cenario[cenario["extra"] == 80].iloc[0]
    assert extra["viavel"]
    assert extra["meses"] < zero["meses"]
    assert extra["juros"] < zero["juros"]


def test_crud_divida_no_banco(banco_temporario):
    from db.repository import (
        excluir_divida,
        listar_dividas_df,
        marcar_divida_quitada,
        salvar_divida,
    )

    did = salvar_divida(
        nome="Financiamento do carro",
        tipo=TIPO_DIVIDA_VEICULO,
        credor="Banco X",
        saldo=40000,
        taxa_juros_aa=18.5,
        parcela_mensal=1200,
    )
    assert did is not None
    df = listar_dividas_df()
    assert len(df) == 1
    assert df.iloc[0]["nome"] == "Financiamento do carro"
    assert float(df.iloc[0]["saldo"]) == 40000

    salvar_divida(
        divida_id=did,
        nome="Financiamento do carro",
        tipo=TIPO_DIVIDA_VEICULO,
        saldo=38000,
        parcela_mensal=1200,
        taxa_juros_aa=18.5,
    )
    df = listar_dividas_df()
    assert float(df.iloc[0]["saldo"]) == 38000

    marcar_divida_quitada(did)
    assert listar_dividas_df().empty
    quitadas = listar_dividas_df(incluir_quitadas=True)
    assert len(quitadas) == 1
    assert quitadas.iloc[0]["status"] == "quitada"

    excluir_divida(did)
    assert listar_dividas_df(incluir_quitadas=True).empty


# --------------------------------------------------------------------------
# Situação pelo contrato (Quadro Resumo do Nubank de 11/05/2026)
# --------------------------------------------------------------------------

HOJE = date(2026, 12, 29)


def _contrato(**kw) -> DadosDivida:
    from dataclasses import replace

    base = DadosDivida(
        nome="Empréstimo Nubank",
        parcela=327.04,
        totais=12,
        primeira=date(2026, 6, 10),
        taxa_am=2.95,
        cet_am=3.282,
        valor_financiado=3268.14,
    )
    return replace(base, **kw)


def test_conversao_de_taxa_e_efetiva_nao_divide_por_12():
    assert abs(mensal_de_anual(47.331) - 3.282) < 0.001
    assert abs(mensal_de_anual(41.748) - 2.95) < 0.001
    assert abs(anual_de_mensal(2.95) - 41.748) < 0.01


def test_taxa_implicita_do_contrato():
    taxa = taxa_implicita_price(3268.14, 12, 327.04)
    assert taxa is not None
    assert abs(taxa - 2.95) < 0.05


def test_somar_meses_limita_ao_fim_do_mes():
    assert somar_meses(date(2026, 1, 31), 1) == date(2026, 2, 28)
    assert somar_meses(date(2027, 5, 10), -11, 10) == date(2026, 6, 10)


def test_situacao_do_contrato_nubank():
    s = situacao_divida(_contrato(), HOJE)
    assert s.parcelas_pagas == 7
    assert s.parcelas_restantes == 5
    assert s.fonte_saldo == FONTE_CALCULADO
    assert abs(s.saldo - 1527.7) < 2
    assert s.falta_pagar == 1635.20
    assert s.juros_futuros is not None
    assert abs(s.juros_futuros - (1635.20 - s.saldo)) < 0.01
    assert s.ja_pago == round(7 * 327.04, 2)
    assert s.proximo_vencimento == date(2027, 1, 10)
    assert s.termina_em == date(2027, 5, 10)
    assert s.taxa_prioridade_am == 3.282
    assert s.alertas == []


def test_parcelas_pagas_avancam_sem_editar():
    antes = situacao_divida(_contrato(), date(2027, 1, 9))
    depois = situacao_divida(_contrato(), date(2027, 1, 10))
    assert antes.parcelas_pagas == 7
    assert depois.parcelas_pagas == 8
    assert depois.saldo < antes.saldo


def test_primeira_parcela_inferida_pelo_fim_previsto():
    d = _contrato(primeira=None, fim=date(2027, 5, 10))
    assert situacao_divida(d, HOJE).parcelas_pagas == 7


def test_parcelas_pagas_manual_avanca_pelo_dia_de_vencimento():
    d = DadosDivida(
        parcela=1387.89,
        totais=48,
        pagas=25,
        pagas_em=date(2026, 9, 14),
        dia=17,
        taxa_am=mensal_de_anual(22.37),
    )
    s = situacao_divida(d, HOJE)
    assert s.parcelas_pagas == 29  # 17/09, 17/10, 17/11 e 17/12
    assert s.parcelas_restantes == 19


def test_saldo_maior_que_tudo_que_falta_e_descartado():
    d = _contrato(saldo_informado=3200.0, saldo_em=HOJE)
    s = situacao_divida(d, HOJE)
    assert s.fonte_saldo == FONTE_CALCULADO
    assert abs(s.saldo - 1527.7) < 2
    assert ALERTA_SALDO_MAIOR in {a.codigo for a in s.alertas}
    assert s.bloqueia_salvar


def test_saldo_igual_a_soma_das_parcelas_e_descartado():
    d = _contrato(saldo_informado=5 * 327.04, saldo_em=HOJE)
    s = situacao_divida(d, HOJE)
    assert s.fonte_saldo == FONTE_CALCULADO
    assert ALERTA_SALDO_SOMA in {a.codigo for a in s.alertas}


def test_saldo_do_banco_vale_e_e_projetado_pelas_parcelas():
    d = _contrato(saldo_informado=1527.70, saldo_em=HOJE)
    s = situacao_divida(d, HOJE)
    assert s.fonte_saldo == FONTE_BANCO
    assert s.saldo == 1527.70
    depois = situacao_divida(d, date(2027, 1, 11))
    calculado = situacao_divida(_contrato(), date(2027, 1, 11))
    assert depois.fonte_saldo == FONTE_BANCO
    assert abs(depois.saldo - calculado.saldo) < 1


def test_saldo_do_banco_muito_diferente_gera_aviso():
    d = _contrato(saldo_informado=1200.0, saldo_em=HOJE)
    s = situacao_divida(d, HOJE)
    assert s.saldo == 1200.0
    assert ALERTA_SALDO_DIVERGE in {a.codigo for a in s.alertas}
    assert not s.bloqueia_salvar


def test_taxa_vazia_e_calculada_pelo_contrato():
    s = situacao_divida(_contrato(taxa_am=0.0), HOJE)
    assert ALERTA_TAXA_CALCULADA in {a.codigo for a in s.alertas}
    assert abs(s.taxa_am - 2.93) < 0.05


def test_taxa_que_nao_fecha_com_o_contrato_gera_aviso():
    s = situacao_divida(_contrato(taxa_am=mensal_de_anual(47.33) * 1.2), HOJE)
    assert ALERTA_TAXA_DIVERGE in {a.codigo for a in s.alertas}


def test_sac_com_valor_financiado_usa_amortizacao_fixa():
    d = DadosDivida(
        sistema="sac",
        parcela=1500.0,
        totais=360,
        primeira=date(2023, 1, 10),
        taxa_am=0.7,
        valor_financiado=180000.0,
    )
    s = situacao_divida(d, date(2026, 12, 10))
    assert s.parcelas_pagas == 48
    assert abs(s.saldo - 500.0 * 312) < 0.01
    assert s.amortizacao is not None and abs(s.amortizacao - 500.0) < 0.01
    assert s.falta_pagar is not None and s.falta_pagar > s.saldo


def test_rotativo_que_nao_cobre_juros_nao_quita():
    d = DadosDivida(sistema="rotativo", parcela=50, taxa_am=12.0, saldo_informado=2000)
    s = situacao_divida(d, HOJE)
    assert s.falta_pagar is None
    assert "nao_quita" in {a.codigo for a in s.alertas}


def _df_contrato() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "id": 1,
                "nome": "Nubank",
                "tipo": TIPO_DIVIDA_PESSOAL,
                "status": "ativa",
                "saldo": 0.0,
                "taxa_juros_aa": anual_de_mensal(2.95),
                "taxa_juros_am": 2.95,
                "cet_am": 3.282,
                "parcela_mensal": 327.04,
                "parcelas_totais": 12,
                "parcelas_pagas": None,
                "data_primeira_parcela": date(2026, 6, 10),
                "valor_financiado": 3268.14,
                "sistema_amortizacao": "price",
            },
            {
                "id": 2,
                "nome": "Carro",
                "tipo": TIPO_DIVIDA_VEICULO,
                "status": "ativa",
                "saldo": 0.0,
                "taxa_juros_aa": 22.37,
                "parcela_mensal": 1387.89,
                "parcelas_totais": 48,
                "parcelas_pagas": 29,
                "parcelas_pagas_em": HOJE,
                "dia_vencimento": 17,
                "sistema_amortizacao": "price",
            },
        ]
    )


def test_so_o_minimo_termina_no_prazo_do_contrato():
    enr = enriquecer_dividas(_df_contrato(), HOJE)
    mini = simular_estrategia(enr, estrategia=ESTRATEGIA_MINIMO)
    assert mini.viavel
    por_nome = {e.nome: e for e in mini.eventos}
    assert por_nome["Nubank"].mes == 5
    assert por_nome["Carro"].mes == 19
    # juros da própria dívida, não o acumulado de todas
    assert por_nome["Nubank"].juros_divida < 120
    assert por_nome["Nubank"].juros_acumulados > por_nome["Nubank"].juros_divida
    assert mini.serie_saldo[0] > mini.serie_saldo[-1] == 0


def test_avalanche_prioriza_pelo_cet():
    df = _df(
        [
            {"nome": "Juros alto", "saldo": 1000, "taxa_juros_aa": 30, "parcela_mensal": 100},
            {"nome": "CET alto", "saldo": 1000, "taxa_juros_aa": 25, "parcela_mensal": 100},
        ]
    )
    df["cet_am"] = [None, 5.0]
    r = simular_estrategia(df, extra_mensal=300, estrategia=ESTRATEGIA_AVALANCHE)
    assert r.ordem_ataque[0] == "CET alto"


def test_crud_divida_com_dados_do_contrato(banco_temporario):
    from db.repository import listar_dividas_df, salvar_divida

    did = salvar_divida(
        nome="Empréstimo Nubank",
        tipo=TIPO_DIVIDA_PESSOAL,
        saldo=0,
        parcela_mensal=327.04,
        parcelas_totais=12,
        taxa_juros_am=2.95,
        cet_am=3.282,
        valor_financiado=3268.14,
        data_primeira_parcela=date(2026, 6, 10),
    )
    assert did is not None
    df = listar_dividas_df()
    assert len(df) == 1, "parcelado sem saldo informado continua ativo"
    row = df.iloc[0]
    assert row["taxa_juros_am"] == 2.95
    assert row["valor_financiado"] == 3268.14
    assert row["data_primeira_parcela"] == date(2026, 6, 10)
    enr = enriquecer_dividas(df, HOJE)
    assert abs(float(enr.iloc[0]["saldo_atual"]) - 1527.7) < 2


def test_migration_converte_taxa_anual_para_mensal(tmp_path, monkeypatch):
    import sqlalchemy as sa
    from alembic.config import Config

    from alembic import command
    from db.engine import RAIZ

    url = f"sqlite:///{tmp_path / 'mig.db'}"
    monkeypatch.setenv("GASTOMETRO_DB_URL", url)
    cfg = Config(str(RAIZ / "alembic.ini"))
    cfg.set_main_option("script_location", str(RAIZ / "alembic"))
    cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(cfg, "c9d5e8a14b22")
    eng = sa.create_engine(url)
    with eng.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO divida (nome, tipo, credor, status, saldo, taxa_juros_aa, "
                "indexador, sistema_amortizacao, parcela_mensal, criado_em, atualizado_em) "
                "VALUES ('X', 'emprestimo_pessoal', '', 'ativa', 100, 47.331, 'pre', "
                "'price', 10, '2026-09-14 10:00:00', '2026-09-14 10:00:00')"
            )
        )
    command.upgrade(cfg, "head")
    with eng.connect() as conn:
        am, saldo_em = conn.execute(
            sa.text("SELECT taxa_juros_am, saldo_em FROM divida")
        ).one()
    eng.dispose()
    assert abs(float(am) - 3.282) < 0.001
    assert str(saldo_em) == "2026-09-14"


def test_sugestao_some_quando_vinculada_a_ficha():
    lanc = pd.DataFrame(
        [
            {
                "descricao": "Financiamento Casa - Caixa",
                "valor": 1500,
                "referencia_mes": f"2025-{m:02d}",
                "categoria": "Financiamento Casa",
                "conta": "Conta",
                "tipo": "despesa",
                "parcela": "",
            }
            for m in range(1, 5)
        ]
    )
    outra_ficha = pd.DataFrame([{"nome": "Casa", "descricao_recorrente": ""}])
    assert not sugerir_a_partir_de_recorrentes(lanc, outra_ficha).empty
    vinculada = pd.DataFrame(
        [{"nome": "Casa", "descricao_recorrente": "financiamento casa - caixa "}]
    )
    assert sugerir_a_partir_de_recorrentes(lanc, vinculada).empty


def test_vincular_recorrente_no_banco(banco_temporario):
    from db.repository import listar_dividas_df, salvar_divida, vincular_recorrente

    did = salvar_divida(nome="Casa", saldo=1000, parcela_mensal=100)
    assert did is not None
    vincular_recorrente(did, "  Financiamento Casa - Caixa ")
    assert listar_dividas_df().iloc[0]["descricao_recorrente"] == "Financiamento Casa - Caixa"
    vincular_recorrente(did, None)
    assert listar_dividas_df().iloc[0]["descricao_recorrente"] == ""


def test_total_a_pagar_no_lugar_do_valor_financiado_gera_aviso_claro():
    s = situacao_divida(_contrato(valor_financiado=3924.46), HOJE)
    codigos = {a.codigo for a in s.alertas}
    assert "valor_financiado_e_total" in codigos
    assert ALERTA_TAXA_DIVERGE not in codigos
    assert s.pct_quitado == 7 / 12  # cai para as parcelas


def test_juros_digitado_errado_por_0_1_ponto_gera_aviso():
    assert ALERTA_TAXA_DIVERGE in {
        a.codigo for a in situacao_divida(_contrato(taxa_am=2.85), HOJE).alertas
    }
    assert ALERTA_TAXA_DIVERGE not in {
        a.codigo for a in situacao_divida(_contrato(taxa_am=2.95), HOJE).alertas
    }


def _contrato_950(**kw) -> DadosDivida:
    from dataclasses import replace

    base = DadosDivida(
        parcela=106.56,
        totais=11,
        primeira=date(2026, 12, 10),
        taxa_am=3.45,
        cet_am=3.816,
        valor_financiado=968.37,
    )
    return replace(base, **kw)


def test_juros_conferidos_pelos_dias_reais_quando_ha_contratacao():
    """Contrato de 16/11/2026 com 1ª parcela em 10/12: só 24 dias até a 1ª."""
    sem_data = situacao_divida(_contrato_950(), HOJE)
    com_data = situacao_divida(_contrato_950(contratacao=date(2026, 11, 16)), HOJE)
    assert ALERTA_TAXA_DIVERGE in {a.codigo for a in sem_data.alertas}
    assert "data da contratação" in next(
        a.texto for a in sem_data.alertas if a.codigo == ALERTA_TAXA_DIVERGE
    )
    assert com_data.alertas == []
    assert com_data.taxa_implicita_am is not None
    assert abs(com_data.taxa_implicita_am - 3.45) < 0.03
    errado = situacao_divida(
        _contrato_950(contratacao=date(2026, 11, 16), taxa_am=3.35), HOJE
    )
    assert ALERTA_TAXA_DIVERGE in {a.codigo for a in errado.alertas}


def test_taxa_implicita_datas_contrato_3200():
    from analytics.dividas import somar_meses, taxa_implicita_datas

    vencs = [somar_meses(date(2026, 6, 10), k, 10) for k in range(12)]
    taxa = taxa_implicita_datas(3268.14, date(2026, 5, 11), vencs, 327.04)
    assert taxa is not None and abs(taxa - 2.95) < 0.03


def test_sac_sem_valor_financiado_estima_ja_pago_e_financiado():
    d = DadosDivida(
        sistema="sac",
        parcela=1569.32,
        totais=360,
        pagas=55,
        pagas_em=HOJE,
        dia=11,
        taxa_am=mensal_de_anual(8.99),
        saldo_informado=143592.69,
        saldo_em=date(2026, 9, 14),
        seguros=77.58,
    )
    s = situacao_divida(d, HOJE)
    assert s.fonte_saldo == FONTE_BANCO
    assert s.saldo < 143592.69  # 3 parcelas venceram depois do extrato
    assert s.ja_pago_estimado and s.ja_pago is not None
    assert 85_000 < s.ja_pago < 100_000
    assert s.valor_financiado_estimado and s.valor_financiado is not None
    assert abs(s.valor_financiado - s.saldo / 305 * 360) < 1
    assert s.pct_quitado is not None and abs(s.pct_quitado - 55 / 360) < 0.01


def test_sac_com_valor_financiado_informado_nao_estima():
    d = DadosDivida(
        sistema="sac",
        parcela=1500.0,
        totais=360,
        primeira=date(2023, 1, 10),
        taxa_am=0.7,
        valor_financiado=180000.0,
    )
    s = situacao_divida(d, date(2026, 12, 10))
    assert s.valor_financiado == 180000.0 and not s.valor_financiado_estimado
    assert s.ja_pago_estimado  # parcelas do SAC variam: sempre estimado
