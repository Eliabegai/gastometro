"""Estoque de dívidas e estratégias de quitação (avalanche / snowball).

Taxas são **efetivas mensais** (como vêm no Quadro Resumo do contrato).
Uma taxa ao ano é convertida por `(1 + a)^(1/12) - 1`, nunca por `a / 12`.

O saldo devedor ("para quitar hoje") é calculado a partir das parcelas que
faltam trazidas a valor presente pela taxa do contrato. Quando a pessoa
informa o valor de quitação do banco, ele vale e é projetado pelas parcelas
pagas desde a data informada. Valores impossíveis (maiores que tudo o que
falta pagar) ou que são a soma das parcelas (incluem juros futuros) são
descartados com aviso.
"""

from __future__ import annotations

import calendar
import math
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Literal

import pandas as pd

from analytics.recorrentes import detectar_recorrentes
from db.models import (
    TIPO_DIVIDA_CARTAO,
    TIPO_DIVIDA_CHEQUE_ESPECIAL,
    TIPO_DIVIDA_CONSIGNADO,
    TIPO_DIVIDA_ESTUDANTIL,
    TIPO_DIVIDA_IMOVEL,
    TIPO_DIVIDA_OUTRO,
    TIPO_DIVIDA_PESSOAL,
    TIPO_DIVIDA_VEICULO,
)

ESTRATEGIA_AVALANCHE = "avalanche"
ESTRATEGIA_SNOWBALL = "snowball"
ESTRATEGIA_MINIMO = "minimo"
Estrategia = Literal["avalanche", "snowball", "minimo"]

MAX_MESES = 600
DIAS_MES = 365.0 / 12.0
_EPS = 0.01
# Sobra de centavos por arredondamento de datas: quita junto com a parcela.
_RESIDUO = 1.0
# Tolerâncias da checagem de saldo informado.
_TOL_SOMA = 0.005
_TOL_DIVERGENCIA = 0.05
# Juros informados x calculados pelo contrato: a capitalização diária do
# banco faz o calculado diferir uns 0,5% do informado (2,93% x 2,95%).
# Acima de 2% (relativo) é erro de digitação ou de campo.
_TOL_TAXA_REL = 0.02
_TOL_TAXA_MIN_PP = 0.02

TIPOS_RECORRENTE_DIVIDA = frozenset({"financiamento", "emprestimo", "fatura_cartao"})

GRUPO_PARCELADO = "parcelado"
GRUPO_IMOVEL = "imovel"
GRUPO_ROTATIVO = "rotativo"

ROTULO_TIPO_DIVIDA: dict[str, str] = {
    TIPO_DIVIDA_IMOVEL: "Financiamento de imóvel",
    TIPO_DIVIDA_VEICULO: "Financiamento de veículo",
    TIPO_DIVIDA_PESSOAL: "Empréstimo pessoal",
    TIPO_DIVIDA_CONSIGNADO: "Empréstimo consignado",
    TIPO_DIVIDA_ESTUDANTIL: "Empréstimo estudantil",
    TIPO_DIVIDA_CARTAO: "Cartão de crédito (rotativo)",
    TIPO_DIVIDA_CHEQUE_ESPECIAL: "Cheque especial",
    TIPO_DIVIDA_OUTRO: "Outra dívida",
}

ROTULO_INDEXADOR = {
    "pre": "Pré-fixada",
    "cdi": "Pós (CDI)",
    "tr": "Pós (TR)",
    "ipca": "Pós (IPCA)",
    "outro": "Outro",
}

ROTULO_SISTEMA = {
    "price": "Price (parcela fixa)",
    "sac": "SAC (parcela decrescente)",
    "rotativo": "Rotativo / mínimo",
    "outro": "Outro",
}

ROTULO_STATUS = {
    "ativa": "Ativa",
    "quitada": "Quitada",
    "renegociada": "Renegociada",
}

MESES_PT = ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"]

# Códigos de alerta. Os dois primeiros impedem salvar a ficha.
ALERTA_SALDO_MAIOR = "saldo_maior_que_total"
ALERTA_SALDO_SOMA = "saldo_soma_parcelas"
ALERTA_SALDO_DIVERGE = "saldo_diverge"
ALERTA_SALDO_ANTIGO = "saldo_antigo"
ALERTA_TAXA_DIVERGE = "taxa_diverge"
ALERTA_VF_TOTAL = "valor_financiado_e_total"
ALERTA_TAXA_CALCULADA = "taxa_calculada"
ALERTA_PARCELAS_TERMINARAM = "parcelas_terminaram"
ALERTA_SAC_ESTIMADO = "sac_estimado"
ALERTA_SAC_SEGUROS = "sac_seguros"
ALERTA_NAO_QUITA = "nao_quita"
ALERTAS_BLOQUEANTES = frozenset({ALERTA_SALDO_MAIOR, ALERTA_SALDO_SOMA})

FONTE_BANCO = "banco"
FONTE_CALCULADO = "calculado"
FONTE_INFORMADO = "informado"
FONTE_SEM_DADOS = "sem dados"


# --------------------------------------------------------------------------
# Taxas, datas e formatação
# --------------------------------------------------------------------------


def rotulo_tipo_divida(tipo: str) -> str:
    return ROTULO_TIPO_DIVIDA.get(tipo, tipo.replace("_", " ").title())


def grupo_do_tipo(tipo: str) -> str:
    """Qual formulário a ficha usa: parcelado, imóvel ou rotativo."""
    if tipo == TIPO_DIVIDA_IMOVEL:
        return GRUPO_IMOVEL
    if tipo in {TIPO_DIVIDA_CARTAO, TIPO_DIVIDA_CHEQUE_ESPECIAL}:
        return GRUPO_ROTATIVO
    return GRUPO_PARCELADO


def mensal_de_anual(taxa_aa_pct: float) -> float:
    """Taxa efetiva anual (%) → efetiva mensal (%)."""
    a = max(float(taxa_aa_pct or 0.0), 0.0) / 100.0
    return ((1.0 + a) ** (1.0 / 12.0) - 1.0) * 100.0


def anual_de_mensal(taxa_am_pct: float) -> float:
    """Taxa efetiva mensal (%) → efetiva anual (%)."""
    m = max(float(taxa_am_pct or 0.0), 0.0) / 100.0
    return ((1.0 + m) ** 12 - 1.0) * 100.0


def taxa_mensal(taxa_aa: float) -> float:
    """Taxa efetiva mensal como fração, a partir da efetiva anual em %."""
    return mensal_de_anual(taxa_aa) / 100.0


def taxa_implicita_price(valor_financiado: float, parcelas: int, parcela: float) -> float | None:
    """Juros mensais (%) que fazem `parcelas` × `parcela` quitar `valor_financiado`."""
    vf, n, p = float(valor_financiado or 0), int(parcelas or 0), float(parcela or 0)
    if vf <= _EPS or n <= 0 or p <= _EPS:
        return None
    if n * p <= vf + _EPS:
        return 0.0

    def valor_presente(i: float) -> float:
        return p * (1.0 - (1.0 + i) ** -n) / i

    lo, hi = 1e-9, 1.0
    if valor_presente(hi) > vf:
        return None
    for _ in range(200):
        mid = (lo + hi) / 2.0
        if valor_presente(mid) > vf:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0 * 100.0


def taxa_implicita_datas(
    valor_financiado: float, contratacao: date, vencimentos: list[date], parcela: float
) -> float | None:
    """Como `taxa_implicita_price`, mas com os dias reais entre a contratação
    e cada vencimento (juros compostos por dia, ano de 365 dias, como no
    Quadro Resumo do Nubank). Necessário quando a 1ª parcela vence antes ou
    depois de um mês da contratação."""
    vf, p = float(valor_financiado or 0), float(parcela or 0)
    dias = [(v - contratacao).days for v in vencimentos]
    if vf <= _EPS or p <= _EPS or not dias or min(dias) <= 0:
        return None
    if len(dias) * p <= vf + _EPS:
        return 0.0

    def valor_presente(i: float) -> float:
        return sum(p / (1.0 + i) ** (d / DIAS_MES) for d in dias)

    lo, hi = 1e-9, 1.0
    if valor_presente(hi) > vf:
        return None
    for _ in range(200):
        mid = (lo + hi) / 2.0
        if valor_presente(mid) > vf:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0 * 100.0


def somar_meses(d: date, meses: int, dia: int | None = None) -> date:
    """`d` + `meses`, no `dia` pedido (ou no dia de `d`), limitado ao fim do mês."""
    total = d.year * 12 + (d.month - 1) + int(meses)
    ano, mes0 = divmod(total, 12)
    mes = mes0 + 1
    ultimo = calendar.monthrange(ano, mes)[1]
    return date(ano, mes, min(int(dia or d.day), ultimo))


def formatar_pct(valor: float, casas: int = 2, *, sinal: bool = False) -> str:
    """`3.282` → `3,28%` (vírgula decimal, como no contrato)."""
    texto = f"{valor:+.{casas}f}" if sinal else f"{valor:.{casas}f}"
    return texto.replace(".", ",") + "%"


_pct = formatar_pct


def mes_ano(d: date | None) -> str:
    if d is None:
        return "—"
    return f"{MESES_PT[d.month - 1]}/{d.year}"


def _fator(i: float, dias: float) -> float:
    """Capitalização composta de `dias` corridos à taxa mensal `i`."""
    if i <= 0 or dias <= 0:
        return 1.0
    return float((1.0 + i) ** (dias / DIAS_MES))


# --------------------------------------------------------------------------
# Cronograma de vencimentos
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Cronograma:
    """Datas de vencimento: pela 1ª parcela (exato) ou só pelo dia do mês."""

    primeira: date | None = None
    dia: int | None = None
    totais: int | None = None

    @property
    def conhecido(self) -> bool:
        return self.primeira is not None or bool(self.dia)

    def vencimento(self, k: int) -> date | None:
        """Data da k-ésima parcela (1-based). Só com a 1ª parcela."""
        if self.primeira is None or k < 1:
            return None
        return somar_meses(self.primeira, k - 1, self.primeira.day)

    def vencimentos_entre(self, inicio: date, fim: date) -> list[date]:
        """Vencimentos em `(inicio, fim]`."""
        if fim <= inicio:
            return []
        out: list[date] = []
        if self.primeira is not None:
            limite = self.totais or MAX_MESES
            for k in range(1, limite + 1):
                v = somar_meses(self.primeira, k - 1, self.primeira.day)
                if v > fim:
                    break
                if v > inicio:
                    out.append(v)
            return out
        if self.dia:
            v = somar_meses(date(inicio.year, inicio.month, 1), 0, self.dia)
            while v <= inicio:
                v = somar_meses(v, 1, self.dia)
            while v <= fim and len(out) < MAX_MESES:
                out.append(v)
                v = somar_meses(v, 1, self.dia)
        return out

    def proximos(self, depois_de: date, quantidade: int) -> list[date]:
        """Os próximos `quantidade` vencimentos depois de `depois_de` (só pelo dia)."""
        if not self.dia or quantidade <= 0:
            return []
        out: list[date] = []
        v = somar_meses(date(depois_de.year, depois_de.month, 1), 0, self.dia)
        while v <= depois_de:
            v = somar_meses(v, 1, self.dia)
        while len(out) < quantidade:
            out.append(v)
            v = somar_meses(v, 1, self.dia)
        return out

    def ultimo_ate(self, data: date) -> date | None:
        """Último vencimento em ou antes de `data`."""
        if self.primeira is not None:
            if self.primeira > data:
                return None
            ultimo = None
            limite = self.totais or MAX_MESES
            for k in range(1, limite + 1):
                v = somar_meses(self.primeira, k - 1, self.primeira.day)
                if v > data:
                    break
                ultimo = v
            return ultimo
        if self.dia:
            v = somar_meses(date(data.year, data.month, 1), 0, self.dia)
            if v > data:
                v = somar_meses(v, -1, self.dia)
            return v
        return None


# --------------------------------------------------------------------------
# Situação de uma dívida hoje
# --------------------------------------------------------------------------


@dataclass
class DadosDivida:
    """Entrada do cálculo, como vem da ficha (ou do formulário)."""

    nome: str = ""
    sistema: str = "price"
    parcela: float = 0.0
    totais: int | None = None
    pagas: int | None = None
    pagas_em: date | None = None
    primeira: date | None = None
    fim: date | None = None
    dia: int | None = None
    taxa_am: float = 0.0
    cet_am: float | None = None
    valor_financiado: float | None = None
    contratacao: date | None = None
    saldo_informado: float = 0.0
    saldo_em: date | None = None
    seguros: float = 0.0


@dataclass
class Alerta:
    codigo: str
    texto: str


@dataclass
class SituacaoDivida:
    saldo: float
    fonte_saldo: str
    saldo_calculado: float | None = None
    parcelas_pagas: int | None = None
    parcelas_restantes: int | None = None
    ja_pago: float | None = None
    ja_pago_estimado: bool = False
    valor_financiado: float | None = None
    valor_financiado_estimado: bool = False
    falta_pagar: float | None = None
    juros_futuros: float | None = None
    pct_quitado: float | None = None
    prazo_meses: int | None = None
    termina_em: date | None = None
    proximo_vencimento: date | None = None
    taxa_am: float = 0.0
    taxa_prioridade_am: float = 0.0
    taxa_implicita_am: float | None = None
    juros_mes: float = 0.0
    amortizacao: float | None = None
    alertas: list[Alerta] = field(default_factory=list)

    @property
    def bloqueia_salvar(self) -> bool:
        return any(a.codigo in ALERTAS_BLOQUEANTES for a in self.alertas)


def _brl(v: float) -> str:
    s = f"{abs(v):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"R$ {s}"


def _cronograma(d: DadosDivida) -> Cronograma:
    primeira = d.primeira
    if primeira is None and d.fim is not None and d.totais:
        primeira = somar_meses(d.fim, -(int(d.totais) - 1), d.fim.day)
    dia = d.dia or (primeira.day if primeira else None)
    return Cronograma(primeira=primeira, dia=dia, totais=d.totais)


def _pagas_em(d: DadosDivida, cron: Cronograma, data: date) -> int | None:
    """Quantas parcelas estavam pagas em `data`."""
    if d.totais is None:
        return None
    if d.pagas is not None and d.pagas_em is not None:
        if data >= d.pagas_em:
            n = d.pagas + len(cron.vencimentos_entre(d.pagas_em, data))
        else:
            n = d.pagas - len(cron.vencimentos_entre(data, d.pagas_em))
    elif d.pagas is not None:
        n = d.pagas
    elif cron.primeira is not None:
        n = len(cron.vencimentos_entre(date.min, data))
    else:
        n = 0
    return max(0, min(int(n), int(d.totais)))


def _eh_sac(d: DadosDivida) -> bool:
    return d.sistema == "sac"


def _saldo_calculado(
    d: DadosDivida,
    i: float,
    p_liq: float,
    restantes: int | None,
    datas: list[date] | None,
    ultimo_venc: date | None,
    hoje: date,
    alertas: list[Alerta],
    ha_saldo_banco: bool,
) -> float | None:
    if restantes is None:
        return None
    if restantes <= 0:
        return 0.0
    if _eh_sac(d):
        if d.valor_financiado and d.totais:
            amort = float(d.valor_financiado) / int(d.totais)
        elif ha_saldo_banco:
            return None
        else:
            amort = p_liq / (1.0 + restantes * i)
            alertas.append(
                Alerta(
                    ALERTA_SAC_ESTIMADO,
                    "Saldo estimado pela parcela atual. Informe o saldo devedor do extrato "
                    "para um valor exato.",
                )
            )
        saldo = amort * restantes
        if ultimo_venc is not None:
            saldo *= _fator(i, (hoje - ultimo_venc).days)
        return saldo
    if i <= 0:
        return restantes * p_liq
    if datas:
        return sum(p_liq / _fator(i, max((v - hoje).days, 0)) for v in datas)
    return p_liq * (1.0 - (1.0 + i) ** -restantes) / i


def _saldo_informado_hoje(
    d: DadosDivida,
    cron: Cronograma,
    i: float,
    p_liq: float,
    hoje: date,
    alertas: list[Alerta],
) -> float | None:
    """Saldo do banco projetado até hoje, ou `None` se ausente ou implausível."""
    s = float(d.saldo_informado or 0.0)
    if s <= _EPS:
        return None
    ref = d.saldo_em or hoje
    restantes_ref: int | None = None
    if d.totais is not None:
        pagas_ref = _pagas_em(d, cron, ref)
        restantes_ref = int(d.totais) - int(pagas_ref or 0)

    if restantes_ref is not None and not _eh_sac(d) and i > 0:
        total_ref = restantes_ref * p_liq
        tolerancia = max(1.0, _TOL_SOMA * total_ref)
        if s > total_ref + tolerancia:
            alertas.append(
                Alerta(
                    ALERTA_SALDO_MAIOR,
                    f"O saldo informado ({_brl(s)}) é maior que tudo o que faltava pagar "
                    f"({restantes_ref} × {_brl(p_liq)} = {_brl(total_ref)}). Parece o valor "
                    "contratado, então o app ignora esse valor e usa o calculado. Deixe o "
                    "campo vazio ou use o valor de quitação do app do banco.",
                )
            )
            return None
        if restantes_ref >= 2 and abs(s - total_ref) <= tolerancia:
            alertas.append(
                Alerta(
                    ALERTA_SALDO_SOMA,
                    f"O saldo informado ({_brl(s)}) é a soma das {restantes_ref} parcelas que "
                    "faltam e inclui juros futuros, então o app ignora esse valor e usa o "
                    "calculado. Deixe o campo vazio ou use o valor de quitação do app do banco.",
                )
            )
            return None

    if d.saldo_em is None or not cron.conhecido or d.totais is None:
        if d.saldo_em is not None and (hoje - d.saldo_em).days > 45:
            alertas.append(
                Alerta(
                    ALERTA_SALDO_ANTIGO,
                    f"Saldo informado em {d.saldo_em:%d/%m/%Y}. Atualize com o valor de hoje.",
                )
            )
        return s

    vencs = cron.vencimentos_entre(d.saldo_em, hoje)
    if restantes_ref is not None:
        vencs = vencs[: max(restantes_ref, 0)]
    amort_sac: float | None = None
    if _eh_sac(d):
        # O saldo do extrato já inclui a correção (TR): a amortização atual é
        # saldo / parcelas restantes, não valor financiado / prazo.
        if restantes_ref:
            amort_sac = s / restantes_ref
        elif d.valor_financiado and d.totais:
            amort_sac = float(d.valor_financiado) / int(d.totais)
    anterior = d.saldo_em
    for v in vencs:
        if amort_sac is not None:
            s -= amort_sac
        else:
            s = s * _fator(i, (v - anterior).days) - p_liq
        s = max(s, 0.0)
        anterior = v
    if s <= _EPS:
        return 0.0
    return s * _fator(i, (hoje - anterior).days)


def _falta_pagar_sem_prazo(
    saldo: float, i: float, p_liq: float, seguros: float
) -> tuple[float | None, int | None]:
    """Total pago e meses, pagando `p_liq` por mês até zerar (rotativo)."""
    s = saldo
    total = 0.0
    for mes in range(1, MAX_MESES + 1):
        if s <= _EPS:
            return total, mes - 1
        j = s * i
        pago = min(p_liq, s + j)
        if pago <= j + 1e-9:
            return None, None
        s = s + j - pago
        total += pago + seguros
    return None, None


def situacao_divida(d: DadosDivida, hoje: date | None = None) -> SituacaoDivida:
    """Onde a dívida está hoje: saldo, parcelas, quanto falta e até quando."""
    hoje = hoje or date.today()
    alertas: list[Alerta] = []
    cron = _cronograma(d)
    parcela = max(float(d.parcela or 0.0), 0.0)
    seguros = min(max(float(d.seguros or 0.0), 0.0), parcela)
    p_liq = parcela - seguros

    taxa_am = max(float(d.taxa_am or 0.0), 0.0)
    taxa_impl: float | None = None
    vf = float(d.valor_financiado or 0.0)
    vf_valido = vf > _EPS
    if vf_valido and d.totais and p_liq > 0 and not _eh_sac(d):
        total_parcelas = int(d.totais) * p_liq
        if vf >= total_parcelas - max(1.0, _TOL_SOMA * total_parcelas):
            vf_valido = False
            alertas.append(
                Alerta(
                    ALERTA_VF_TOTAL,
                    f"O valor financiado ({_brl(vf)}) é igual ou maior "
                    f"que a soma das {int(d.totais)} parcelas ({_brl(total_parcelas)}): parece o "
                    "'Total a pagar'. Use o 'Valor Total Financiado' do contrato (valor liberado "
                    "+ IOF), que é menor.",
                )
            )
    com_datas = False
    if vf_valido and d.totais and p_liq > 0 and not _eh_sac(d):
        if d.contratacao is not None and cron.primeira is not None:
            vencs = [v for k in range(1, int(d.totais) + 1) if (v := cron.vencimento(k))]
            taxa_impl = taxa_implicita_datas(vf, d.contratacao, vencs, p_liq)
            com_datas = taxa_impl is not None
        if not com_datas:
            taxa_impl = taxa_implicita_price(vf, int(d.totais), p_liq)
        if taxa_impl is not None:
            if taxa_am <= 0:
                taxa_am = taxa_impl
                alertas.append(
                    Alerta(
                        ALERTA_TAXA_CALCULADA,
                        f"Juros calculados pelo app a partir do contrato: {_pct(taxa_impl, 2)} a.m.",
                    )
                )
            elif abs(taxa_impl - taxa_am) > max(_TOL_TAXA_MIN_PP, _TOL_TAXA_REL * taxa_impl):
                alertas.append(
                    Alerta(
                        ALERTA_TAXA_DIVERGE,
                        f"Com esse valor financiado, parcela e quantidade, os juros seriam "
                        f"{_pct(taxa_impl, 2)} a.m., não {_pct(taxa_am, 2)}. Confira o contrato."
                        + (
                            ""
                            if com_datas
                            else " Se a 1ª parcela não venceu um mês depois da contratação, "
                            "informe a data da contratação: a conta passa a usar os dias reais."
                        ),
                    )
                )
    i = taxa_am / 100.0

    pagas = _pagas_em(d, cron, hoje)
    restantes = int(d.totais) - int(pagas) if d.totais is not None and pagas is not None else None

    datas: list[date] | None = None
    if restantes is not None and restantes > 0:
        if cron.primeira is not None and d.totais is not None and pagas is not None:
            datas = [
                v
                for k in range(int(pagas) + 1, int(d.totais) + 1)
                if (v := cron.vencimento(k)) is not None
            ]
        elif cron.dia:
            datas = cron.proximos(hoje, restantes)
    elif restantes == 0:
        datas = []
    ultimo_venc = cron.ultimo_ate(hoje) if cron.conhecido else None

    saldo_banco = _saldo_informado_hoje(d, cron, i, p_liq, hoje, alertas)
    saldo_calc = _saldo_calculado(
        d, i, p_liq, restantes, datas, ultimo_venc, hoje, alertas, saldo_banco is not None
    )

    if saldo_banco is not None:
        saldo, fonte = saldo_banco, FONTE_BANCO
        if d.totais is None:
            fonte = FONTE_INFORMADO
        if (
            saldo_calc is not None
            and saldo_calc > _EPS
            and abs(saldo_banco - saldo_calc) / saldo_calc > _TOL_DIVERGENCIA
        ):
            dif = (saldo_banco - saldo_calc) / saldo_calc * 100
            alertas.append(
                Alerta(
                    ALERTA_SALDO_DIVERGE,
                    f"O saldo informado difere {_pct(dif, 0, sinal=True)} do calculado ({_brl(saldo_calc)}). "
                    "O app usa o informado. Confira a taxa e as parcelas.",
                )
            )
    elif saldo_calc is not None:
        saldo, fonte = saldo_calc, FONTE_CALCULADO
    elif float(d.saldo_informado or 0) > _EPS:
        saldo, fonte = float(d.saldo_informado), FONTE_INFORMADO
    else:
        saldo, fonte = 0.0, FONTE_SEM_DADOS
    saldo = max(saldo, 0.0)

    falta: float | None
    prazo: int | None
    amort: float | None = None
    if restantes is not None:
        prazo = restantes
        if restantes <= 0:
            falta = 0.0
        elif _eh_sac(d):
            amort = saldo / restantes
            falta = saldo + i * amort * restantes * (restantes + 1) / 2.0 + seguros * restantes
            devido = amort + saldo * i
            sobra = p_liq - devido
            if seguros <= 0 and sobra > max(5.0, 0.02 * parcela):
                alertas.append(
                    Alerta(
                        ALERTA_SAC_SEGUROS,
                        f"A parcela ({_brl(parcela)}) é {_brl(sobra)} maior que amortização + "
                        f"juros ({_brl(devido)}). A diferença costuma ser seguro (MIP/DFI) e "
                        "taxa de administração: informe em 'Seguros e taxas na parcela'.",
                    )
                )
            elif sobra < -max(5.0, 0.02 * parcela):
                alertas.append(
                    Alerta(
                        ALERTA_SAC_SEGUROS,
                        f"A parcela ({_brl(parcela)}) é menor que amortização + juros "
                        f"({_brl(devido)}). Confira o saldo devedor, a taxa e as parcelas restantes.",
                    )
                )
        else:
            falta = restantes * parcela
    else:
        falta, prazo = _falta_pagar_sem_prazo(saldo, i, p_liq, seguros)
        if falta is None and saldo > _EPS:
            alertas.append(
                Alerta(
                    ALERTA_NAO_QUITA,
                    "Com esse pagamento mensal a dívida não diminui: ele não cobre os juros.",
                )
            )

    juros_futuros = None
    if falta is not None:
        juros_futuros = max(falta - saldo - seguros * int(prazo or 0), 0.0)

    if restantes == 0 and saldo <= _EPS:
        alertas.append(
            Alerta(
                ALERTA_PARCELAS_TERMINARAM,
                "Todas as parcelas já venceram. Se a última foi paga, marque como quitada.",
            )
        )

    ja_pago: float | None = None
    ja_pago_estimado = False
    vf_final: float | None = vf if vf_valido else None
    vf_estimado = False
    if _eh_sac(d) and d.totais and pagas is not None:
        n_tot = int(d.totais)
        amort_hist: float | None = None
        if vf_valido:
            amort_hist = vf / n_tot
        elif restantes:
            amort_hist = saldo / restantes
        if amort_hist is not None:
            if not vf_valido:
                vf_final, vf_estimado = amort_hist * n_tot, True
            if pagas:
                # Parcela k do SAC = amortização + juros sobre o saldo antes dela.
                soma_saldos = pagas * (n_tot + 1) - pagas * (pagas + 1) / 2.0
                ja_pago = pagas * amort_hist + i * amort_hist * soma_saldos + seguros * pagas
                ja_pago_estimado = True
    elif pagas:
        ja_pago = float(pagas) * parcela
    pct: float | None = None
    if vf_final:
        pct = min(max(1.0 - saldo / vf_final, 0.0), 1.0)
    elif d.totais and pagas is not None:
        pct = pagas / int(d.totais)

    termina: date | None = None
    if datas:
        termina = datas[-1]
    elif restantes == 0:
        termina = cron.ultimo_ate(hoje) if cron.conhecido else None
    elif prazo:
        termina = somar_meses(hoje, prazo)

    taxa_prio = float(d.cet_am) if d.cet_am and float(d.cet_am) > 0 else taxa_am

    return SituacaoDivida(
        saldo=round(saldo, 2),
        fonte_saldo=fonte,
        saldo_calculado=round(saldo_calc, 2) if saldo_calc is not None else None,
        parcelas_pagas=pagas,
        parcelas_restantes=restantes,
        ja_pago=round(ja_pago, 2) if ja_pago is not None else None,
        ja_pago_estimado=ja_pago_estimado,
        valor_financiado=round(vf_final, 2) if vf_final is not None else None,
        valor_financiado_estimado=vf_estimado,
        falta_pagar=round(falta, 2) if falta is not None else None,
        juros_futuros=round(juros_futuros, 2) if juros_futuros is not None else None,
        pct_quitado=pct,
        prazo_meses=prazo,
        termina_em=termina,
        proximo_vencimento=datas[0] if datas else None,
        taxa_am=taxa_am,
        taxa_prioridade_am=taxa_prio,
        taxa_implicita_am=taxa_impl,
        juros_mes=round(saldo * i, 2),
        amortizacao=amort,
        alertas=alertas,
    )


# --------------------------------------------------------------------------
# DataFrame de fichas → situação
# --------------------------------------------------------------------------


def _vazio(v: Any) -> bool:
    if v is None:
        return True
    try:
        return bool(pd.isna(v))
    except (TypeError, ValueError):
        return False


def _num(v: Any) -> float | None:
    if _vazio(v):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _int(v: Any) -> int | None:
    n = _num(v)
    return int(n) if n is not None else None


def _data(v: Any) -> date | None:
    if _vazio(v):
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    try:
        return pd.Timestamp(v).date()
    except (TypeError, ValueError):
        return None


def taxa_am_da_linha(row: Any) -> float:
    """Juros efetivos mensais (%) da ficha; cai para a taxa anual antiga."""
    am = _num(row.get("taxa_juros_am"))
    if am is not None and am > 0:
        return am
    return mensal_de_anual(_num(row.get("taxa_juros_aa")) or 0.0)


def dados_da_linha(row: Any) -> DadosDivida:
    totais = _int(row.get("parcelas_totais"))
    return DadosDivida(
        nome=str(row.get("nome") or ""),
        sistema=str(row.get("sistema_amortizacao") or "price"),
        parcela=_num(row.get("parcela_mensal")) or 0.0,
        totais=totais if totais else None,
        pagas=_int(row.get("parcelas_pagas")),
        pagas_em=_data(row.get("parcelas_pagas_em")),
        primeira=_data(row.get("data_primeira_parcela")),
        fim=_data(row.get("data_fim_prevista")),
        dia=_int(row.get("dia_vencimento")) or None,
        taxa_am=taxa_am_da_linha(row),
        cet_am=_num(row.get("cet_am")),
        valor_financiado=_num(row.get("valor_financiado")),
        contratacao=_data(row.get("data_contratacao")),
        saldo_informado=_num(row.get("saldo")) or 0.0,
        saldo_em=_data(row.get("saldo_em")),
        seguros=_num(row.get("seguros_mensais")) or 0.0,
    )


COLUNAS_SITUACAO = [
    "saldo_atual",
    "fracao_primeiro_mes",
    "fonte_saldo",
    "saldo_calculado",
    "parcelas_pagas_hoje",
    "parcelas_restantes",
    "ja_pago",
    "ja_pago_estimado",
    "valor_financiado_calc",
    "valor_financiado_estimado",
    "falta_pagar",
    "juros_futuros",
    "pct_quitado",
    "prazo_meses",
    "termina_em",
    "proximo_vencimento",
    "taxa_am",
    "taxa_prioridade_am",
    "juros_mes",
    "amortizacao",
    "seguros",
    "alertas",
]


def fracao_primeiro_mes(s: SituacaoDivida, hoje: date) -> float:
    """Fração de mês até o próximo vencimento (juros do 1º mês simulado).

    Se a próxima parcela vence em 12 dias, o primeiro mês da simulação cobra
    só 12 dias de juros sobre o saldo de hoje.
    """
    if s.proximo_vencimento is None:
        return 1.0
    dias = (s.proximo_vencimento - hoje).days
    return min(max(dias / DIAS_MES, 0.0), 1.0)


def enriquecer_dividas(df: pd.DataFrame, hoje: date | None = None) -> pd.DataFrame:
    """Acrescenta as colunas de `SituacaoDivida` a cada ficha."""
    if df is None or df.empty:
        return pd.DataFrame(columns=[*(df.columns if df is not None else []), *COLUNAS_SITUACAO])
    hoje = hoje or date.today()
    linhas: list[dict[str, Any]] = []
    for _, row in df.iterrows():
        dados = dados_da_linha(row)
        if str(row.get("status", "ativa")) == "quitada":
            linhas.append(
                {
                    "saldo_atual": 0.0,
                    "fracao_primeiro_mes": 1.0,
                    "fonte_saldo": FONTE_SEM_DADOS,
                    "saldo_calculado": None,
                    "parcelas_pagas_hoje": dados.totais,
                    "parcelas_restantes": 0 if dados.totais else None,
                    "ja_pago": None,
                    "ja_pago_estimado": False,
                    "valor_financiado_calc": dados.valor_financiado,
                    "valor_financiado_estimado": False,
                    "falta_pagar": 0.0,
                    "juros_futuros": 0.0,
                    "pct_quitado": 1.0,
                    "prazo_meses": 0,
                    "termina_em": None,
                    "proximo_vencimento": None,
                    "taxa_am": dados.taxa_am,
                    "taxa_prioridade_am": dados.cet_am or dados.taxa_am,
                    "juros_mes": 0.0,
                    "amortizacao": None,
                    "seguros": dados.seguros,
                    "alertas": [],
                }
            )
            continue
        s = situacao_divida(dados, hoje)
        linhas.append(
            {
                "saldo_atual": s.saldo,
                "fracao_primeiro_mes": fracao_primeiro_mes(s, hoje),
                "fonte_saldo": s.fonte_saldo,
                "saldo_calculado": s.saldo_calculado,
                "parcelas_pagas_hoje": s.parcelas_pagas,
                "parcelas_restantes": s.parcelas_restantes,
                "ja_pago": s.ja_pago,
                "ja_pago_estimado": s.ja_pago_estimado,
                "valor_financiado_calc": s.valor_financiado,
                "valor_financiado_estimado": s.valor_financiado_estimado,
                "falta_pagar": s.falta_pagar,
                "juros_futuros": s.juros_futuros,
                "pct_quitado": s.pct_quitado,
                "prazo_meses": s.prazo_meses,
                "termina_em": s.termina_em,
                "proximo_vencimento": s.proximo_vencimento,
                "taxa_am": s.taxa_am,
                "taxa_prioridade_am": s.taxa_prioridade_am,
                "juros_mes": s.juros_mes,
                "amortizacao": s.amortizacao,
                "seguros": min(dados.seguros, dados.parcela),
                "alertas": [a.texto for a in s.alertas],
            }
        )
    extra = pd.DataFrame(linhas, index=df.index)
    base = df.drop(columns=[c for c in COLUNAS_SITUACAO if c in df.columns])
    return pd.concat([base, extra], axis=1)


def _ativas_enriquecidas(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame()
    enr = df if "saldo_atual" in df.columns else enriquecer_dividas(df)
    if "status" in enr.columns:
        enr = enr[enr["status"] != "quitada"]
    return enr


def juros_mensal_atual(saldo: float, taxa_aa: float) -> float:
    return max(float(saldo), 0.0) * taxa_mensal(taxa_aa)


def _prazo_meses_i(saldo: float, i: float, parcela: float) -> int | None:
    s = max(float(saldo), 0.0)
    p = max(float(parcela), 0.0)
    if s <= _EPS:
        return 0
    if p <= _EPS:
        return None
    if i <= 0:
        return int(math.ceil(s / p - 1e-12))
    if p <= s * i + _EPS:
        return None
    n = math.log(p / (p - s * i)) / math.log(1.0 + i)
    return max(int(math.ceil(n - 1e-9)), 1)


def prazo_price_meses(saldo: float, taxa_aa: float, parcela: float) -> int | None:
    """Meses restantes pagando só a parcela (Price). `None` se não zera."""
    return _prazo_meses_i(saldo, taxa_mensal(taxa_aa), parcela)


def resumo_estoque(df: pd.DataFrame) -> dict[str, float]:
    """Totais das dívidas ativas (enriquece o DataFrame se preciso)."""
    vazio = {
        "qtde": 0,
        "saldo": 0.0,
        "parcela": 0.0,
        "falta_pagar": 0.0,
        "juros_futuros": 0.0,
        "juros_mes": 0.0,
        "taxa_media": 0.0,
    }
    ativas = _ativas_enriquecidas(df)
    if ativas.empty:
        return vazio
    saldo = float(ativas["saldo_atual"].sum())
    taxa_media = (
        float((ativas["saldo_atual"] * ativas["taxa_am"]).sum() / saldo) if saldo > 0 else 0.0
    )
    falta = ativas["falta_pagar"].where(ativas["falta_pagar"].notna(), ativas["saldo_atual"])
    return {
        "qtde": int(len(ativas)),
        "saldo": saldo,
        "parcela": float(ativas["parcela_mensal"].sum()),
        "falta_pagar": float(falta.sum()),
        "juros_futuros": float(ativas["juros_futuros"].fillna(0).sum()),
        "juros_mes": float(ativas["juros_mes"].sum()),
        "taxa_media": taxa_media,
    }


# --------------------------------------------------------------------------
# Destruidor: simulação mês a mês
# --------------------------------------------------------------------------


@dataclass
class EstadoDivida:
    id: int
    nome: str
    saldo: float
    taxa: float  # efetiva mensal, fração
    prioridade: float  # % a.m. usada na avalanche (CET quando houver)
    parcela: float
    seguros: float = 0.0
    sistema: str = "price"
    amortizacao: float | None = None
    fracao_primeiro_mes: float = 1.0
    juros_pagos: float = 0.0
    total_pago: float = 0.0
    quitada: bool = False


@dataclass
class EventoQuitacao:
    mes: int
    divida_id: int
    nome: str
    juros_acumulados: float
    juros_divida: float = 0.0
    pago_divida: float = 0.0


@dataclass
class ResultadoEstrategia:
    estrategia: str
    meses: int
    juros_totais: float
    ordem: list[str]
    eventos: list[EventoQuitacao] = field(default_factory=list)
    viavel: bool = True
    aviso: str | None = None
    saldo_remanescente: float = 0.0
    ordem_ataque: list[str] = field(default_factory=list)
    serie_saldo: list[float] = field(default_factory=list)
    total_pago: float = 0.0


def _estados_de_df(df: pd.DataFrame) -> list[EstadoDivida]:
    ativas = _ativas_enriquecidas(df)
    estados: list[EstadoDivida] = []
    for _, row in ativas.iterrows():
        saldo = float(row.get("saldo_atual", 0) or 0)
        if saldo <= _EPS:
            continue
        amort = _num(row.get("amortizacao"))
        estados.append(
            EstadoDivida(
                id=int(row.get("id") or 0),
                nome=str(row.get("nome", "")),
                saldo=saldo,
                taxa=float(row.get("taxa_am", 0) or 0) / 100.0,
                prioridade=float(row.get("taxa_prioridade_am", 0) or 0),
                parcela=float(row.get("parcela_mensal", 0) or 0),
                seguros=float(row.get("seguros", 0) or 0),
                sistema=str(row.get("sistema_amortizacao") or "price"),
                amortizacao=amort if amort and amort > 0 else None,
                fracao_primeiro_mes=_num(row.get("fracao_primeiro_mes")) or 1.0,
            )
        )
    return estados


def _chave_ataque(estrategia: str):
    if estrategia == ESTRATEGIA_SNOWBALL:
        return lambda d: (d.saldo, -d.prioridade, d.nome)
    return lambda d: (-d.prioridade, d.saldo, d.nome)


def _escolher_alvo(ativos: list[EstadoDivida], estrategia: str) -> EstadoDivida | None:
    vivos = [d for d in ativos if d.saldo > _EPS]
    if not vivos:
        return None
    return min(vivos, key=_chave_ataque(estrategia))


def _pagamento_minimo(d: EstadoDivida, juros_mes: float) -> float:
    """Parcela sem seguros/taxas; no SAC, amortização fixa + juros do mês."""
    if d.sistema == "sac" and d.amortizacao:
        devido = d.amortizacao + juros_mes
    else:
        devido = max(d.parcela - d.seguros, 0.0)
    if d.saldo - devido < max(_RESIDUO, 0.02 * devido):
        return d.saldo
    return devido


def simular_estrategia(
    df: pd.DataFrame,
    *,
    extra_mensal: float = 0.0,
    estrategia: str = ESTRATEGIA_AVALANCHE,
    max_meses: int = MAX_MESES,
) -> ResultadoEstrategia:
    """Simula a quitação mês a mês.

    Avalanche e snowball mantêm o orçamento constante (soma das parcelas de
    hoje + extra): quando uma dívida zera, a parcela dela vai para a próxima.
    "Só o mínimo" paga cada parcela até o fim, sem extra e sem redirecionar.
    """
    estados = _estados_de_df(df)
    if not estados:
        return ResultadoEstrategia(
            estrategia=estrategia,
            meses=0,
            juros_totais=0.0,
            ordem=[],
            viavel=True,
            aviso="Nenhuma dívida ativa com saldo.",
        )

    usar_extra_no_alvo = estrategia != ESTRATEGIA_MINIMO
    extra = max(float(extra_mensal), 0.0) if usar_extra_no_alvo else 0.0
    orcamento = sum(d.parcela for d in estados) + extra
    juros_totais = 0.0
    eventos: list[EventoQuitacao] = []
    ordem: list[str] = []
    aviso: str | None = None
    ordem_ataque = (
        [d.nome for d in sorted(estados, key=_chave_ataque(estrategia))]
        if usar_extra_no_alvo
        else []
    )
    serie = [round(sum(d.saldo for d in estados), 2)]

    for d in estados:
        j = d.saldo * d.taxa
        if extra == 0 and _pagamento_minimo(d, j) + 1e-9 < j:
            aviso = (
                f"{d.nome}: a parcela não cobre os juros do mês "
                f"(~{_brl(j)}). Sem extra, a dívida não diminui."
            )

    def registrar(d: EstadoDivida, mes: int) -> None:
        if d.saldo <= _EPS and not d.quitada:
            d.saldo = 0.0
            d.quitada = True
            ordem.append(d.nome)
            eventos.append(
                EventoQuitacao(
                    mes=mes,
                    divida_id=d.id,
                    nome=d.nome,
                    juros_acumulados=round(juros_totais, 2),
                    juros_divida=round(d.juros_pagos, 2),
                    pago_divida=round(d.total_pago, 2),
                )
            )

    for mes in range(1, max_meses + 1):
        vivos = [d for d in estados if d.saldo > _EPS]
        if not vivos:
            break
        juros_do_mes: dict[int, float] = {}
        for idx, d in enumerate(estados):
            if d.saldo <= _EPS:
                continue
            if mes == 1 and d.fracao_primeiro_mes < 1.0:
                j = d.saldo * ((1.0 + d.taxa) ** d.fracao_primeiro_mes - 1.0)
            else:
                j = d.saldo * d.taxa
            d.saldo += j
            d.juros_pagos += j
            juros_totais += j
            juros_do_mes[idx] = j

        restante = orcamento
        for idx, d in enumerate(estados):
            if d.saldo <= _EPS:
                continue
            seguro = min(d.seguros, restante)
            d.total_pago += seguro
            restante -= seguro
            pago = min(_pagamento_minimo(d, juros_do_mes.get(idx, 0.0)), restante)
            d.saldo -= pago
            d.total_pago += pago
            restante -= pago
            registrar(d, mes)

        if usar_extra_no_alvo:
            while restante > _EPS:
                alvo = _escolher_alvo(estados, estrategia)
                if alvo is None:
                    break
                pago = min(restante, alvo.saldo)
                alvo.saldo -= pago
                alvo.total_pago += pago
                restante -= pago
                registrar(alvo, mes)

        serie.append(round(sum(d.saldo for d in estados if d.saldo > _EPS), 2))

    remanescente = sum(d.saldo for d in estados if d.saldo > _EPS)
    meses = len(serie) - 1
    viavel = remanescente <= _EPS
    if not viavel:
        aviso = aviso or (
            "Não quitou no horizonte simulado (50 anos). Aumente o extra ou confira as taxas."
        )
    return ResultadoEstrategia(
        estrategia=estrategia,
        meses=meses,
        juros_totais=round(juros_totais, 2),
        ordem=ordem,
        eventos=eventos,
        viavel=viavel,
        aviso=aviso,
        saldo_remanescente=round(remanescente, 2),
        ordem_ataque=ordem_ataque,
        serie_saldo=serie,
        total_pago=round(sum(d.total_pago for d in estados), 2),
    )


def comparar_estrategias(
    df: pd.DataFrame, *, extra_mensal: float = 0.0
) -> dict[str, ResultadoEstrategia]:
    """Roda avalanche, snowball e só-mínimo no mesmo recorte."""
    enr = _ativas_enriquecidas(df)
    return {
        ESTRATEGIA_AVALANCHE: simular_estrategia(
            enr, extra_mensal=extra_mensal, estrategia=ESTRATEGIA_AVALANCHE
        ),
        ESTRATEGIA_SNOWBALL: simular_estrategia(
            enr, extra_mensal=extra_mensal, estrategia=ESTRATEGIA_SNOWBALL
        ),
        ESTRATEGIA_MINIMO: simular_estrategia(enr, extra_mensal=0.0, estrategia=ESTRATEGIA_MINIMO),
    }


def cenarios_extra(
    df: pd.DataFrame,
    extras: list[float],
    *,
    estrategia: str = ESTRATEGIA_AVALANCHE,
) -> pd.DataFrame:
    """Compara prazos e juros para vários valores de extra mensal."""
    enr = _ativas_enriquecidas(df)
    linhas = []
    vistos: set[float] = set()
    for extra in extras:
        valor = max(float(extra), 0.0)
        if valor in vistos:
            continue
        vistos.add(valor)
        r = simular_estrategia(enr, extra_mensal=valor, estrategia=estrategia)
        linhas.append(
            {
                "extra": valor,
                "meses": r.meses if r.viavel else None,
                "juros": r.juros_totais,
                "viavel": r.viavel,
            }
        )
    return pd.DataFrame(linhas)


def cronograma_eventos(resultado: ResultadoEstrategia) -> pd.DataFrame:
    colunas = ["mês", "dívida", "juros da dívida", "total pago na dívida", "juros acumulados"]
    if not resultado.eventos:
        return pd.DataFrame(columns=colunas)
    return pd.DataFrame(
        [
            {
                "mês": e.mes,
                "dívida": e.nome,
                "juros da dívida": e.juros_divida,
                "total pago na dívida": e.pago_divida,
                "juros acumulados": e.juros_acumulados,
            }
            for e in resultado.eventos
        ],
        columns=colunas,
    )


# --------------------------------------------------------------------------
# Sugestões a partir dos lançamentos recorrentes
# --------------------------------------------------------------------------


def credor_do_nome(nome: str) -> str:
    """Pega o trecho depois do último ` - ` (`Financiamento Casa - Caixa`)."""
    texto = (nome or "").strip()
    if " - " not in texto:
        return ""
    return texto.rsplit(" - ", 1)[-1].strip()


def sistema_padrao_tipo(tipo: str) -> str:
    if tipo in {TIPO_DIVIDA_CARTAO, TIPO_DIVIDA_CHEQUE_ESPECIAL}:
        return "rotativo"
    if tipo == TIPO_DIVIDA_IMOVEL:
        return "sac"
    return "price"


def indexador_padrao_tipo(tipo: str) -> str:
    if tipo == TIPO_DIVIDA_IMOVEL:
        return "tr"
    return "pre"


def _inferir_tipo_recorrente(tipo_recorrente: str, descricao: str, categoria: str) -> str:
    blob = f"{descricao} {categoria}".lower()
    if tipo_recorrente == "fatura_cartao" or "cartão" in blob or "cartao" in blob:
        return TIPO_DIVIDA_CARTAO
    if "casa" in blob or "imóv" in blob or "imov" in blob:
        return TIPO_DIVIDA_IMOVEL
    if "carro" in blob or "veíc" in blob or "veic" in blob:
        return TIPO_DIVIDA_VEICULO
    if "consignado" in blob:
        return TIPO_DIVIDA_CONSIGNADO
    if tipo_recorrente == "emprestimo":
        return TIPO_DIVIDA_PESSOAL
    if tipo_recorrente == "financiamento":
        return TIPO_DIVIDA_OUTRO
    return TIPO_DIVIDA_OUTRO


def padroes_de_divida(lancamentos: pd.DataFrame) -> pd.DataFrame:
    """Recorrentes com cara de dívida (financiamento, empréstimo, fatura)."""
    if lancamentos is None or lancamentos.empty:
        return pd.DataFrame()
    padroes = detectar_recorrentes(lancamentos)
    if padroes.empty or "tipo_recorrente" not in padroes.columns:
        return pd.DataFrame()
    return padroes[padroes["tipo_recorrente"].isin(TIPOS_RECORRENTE_DIVIDA)].copy()


def sugerir_a_partir_de_recorrentes(
    lancamentos: pd.DataFrame,
    dividas: pd.DataFrame,
) -> pd.DataFrame:
    """Padrões de financiamento/empréstimo ainda sem ficha de dívida.

    Some da lista o padrão cujo nome é igual ao de uma ficha ou que está
    vinculado a uma (`descricao_recorrente`).
    """
    candidatos = padroes_de_divida(lancamentos)
    if candidatos.empty:
        return pd.DataFrame()

    nomes_existentes: set[str] = set()
    if dividas is not None and not dividas.empty:
        colunas = [c for c in ("nome", "descricao_recorrente") if c in dividas.columns]
        for coluna in colunas:
            nomes_existentes |= {
                str(n).strip().lower() for n in dividas[coluna] if str(n or "").strip()
            }

    linhas = []
    for _, row in candidatos.iterrows():
        nome = str(row.get("descricao", "")).strip()
        if not nome or nome.lower() in nomes_existentes:
            continue
        tipo = _inferir_tipo_recorrente(
            str(row.get("tipo_recorrente", "")),
            nome,
            str(row.get("categoria", "") or ""),
        )
        linhas.append(
            {
                "nome": nome,
                "tipo": tipo,
                "credor": credor_do_nome(nome),
                "parcela_sugerida": float(row.get("media_mensal", 0) or 0),
                "categoria": str(row.get("categoria", "") or ""),
                "meses": int(row.get("meses", 0) or 0),
                "tipo_recorrente": str(row.get("tipo_recorrente", "")),
                "sistema_amortizacao": sistema_padrao_tipo(tipo),
                "indexador": indexador_padrao_tipo(tipo),
            }
        )
    if not linhas:
        return pd.DataFrame()
    return pd.DataFrame(linhas).sort_values("parcela_sugerida", ascending=False)
