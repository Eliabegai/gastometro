"""Modelos SQLModel das tabelas do banco.

Convenções:
  - IDs autoincrementais (`int | None` com `primary_key=True`).
  - `valor` em `Decimal(12, 2)` — sempre positivo. `tipo` (despesa /
    receita / estorno) decide a direção do fluxo de caixa.
  - `hash_dedupe` é índice único para garantir idempotência de imports
    (mesma transação reimportada do PDF ou da planilha não duplica).
  - `referencia_mes` em `YYYY-MM` (string) — facilita ordenação e
    agrupamento sem dependência de locale.

Os "tipos enumerados" (tipo de conta, tipo de lançamento, fonte) são
strings livres validadas pelos constants em `TIPOS_*` abaixo. Isso evita
problemas de migração quando um valor novo precisa ser introduzido —
basta acrescentar à constante; o banco aceita strings arbitrárias.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

from sqlmodel import Field, SQLModel


def _agora_utc() -> datetime:
    """Substitui `datetime.utcnow()` (deprecado em 3.12+). Usa
    `timezone.utc` em vez de `datetime.UTC` por compat com Python 3.10."""
    return datetime.now(timezone.utc)


TIPO_CONTA_CARTAO = "cartao_credito"
TIPO_CONTA_CORRENTE = "conta_corrente"
TIPO_CONTA_DINHEIRO = "dinheiro"
TIPO_CONTA_OUTRO = "outro"
TIPOS_CONTA = {
    TIPO_CONTA_CARTAO,
    TIPO_CONTA_CORRENTE,
    TIPO_CONTA_DINHEIRO,
    TIPO_CONTA_OUTRO,
}

TIPO_CATEGORIA_DESPESA = "despesa"
TIPO_CATEGORIA_RECEITA = "receita"
TIPOS_CATEGORIA = {TIPO_CATEGORIA_DESPESA, TIPO_CATEGORIA_RECEITA}

TIPO_LANCAMENTO_DESPESA = "despesa"
TIPO_LANCAMENTO_RECEITA = "receita"
TIPO_LANCAMENTO_ESTORNO = "estorno"
TIPO_LANCAMENTO_TRANSFERENCIA = "transferencia"
TIPOS_LANCAMENTO = {
    TIPO_LANCAMENTO_DESPESA,
    TIPO_LANCAMENTO_RECEITA,
    TIPO_LANCAMENTO_ESTORNO,
    TIPO_LANCAMENTO_TRANSFERENCIA,
}

FONTE_PDF = "pdf_fatura"
FONTE_PLANILHA = "planilha_historico"
FONTE_MANUAL = "manual"
FONTE_EXCEL_LEGADO = "excel_legado"
FONTE_CSV = "csv"
FONTES = {FONTE_PDF, FONTE_PLANILHA, FONTE_MANUAL, FONTE_EXCEL_LEGADO, FONTE_CSV}

# Streamlit reexecuta módulos no rerun; sem isso o SQLAlchemy reclama que a
# tabela já existe no MetaData global.
_TABLE_ARGS: dict[str, bool] = {"extend_existing": True}


class Pessoa(SQLModel, table=True):
    """Quem é o dono/responsável por uma despesa ou receita.

    Lançamentos com `pessoa_id is None` são tratados como conjuntos
    (do casal). Útil pra contas de casa que não pertencem a um único
    titular.

    Nota: relationships ORM (`contas`, `lancamentos`) foram omitidas
    intencionalmente — SQLModel + SQLAlchemy 2.x tem fricção com
    forward references em projetos com `from __future__ import
    annotations`. Pra navegação cross-tabela, use joins explícitos
    no `db.repository` (mais legível e performático).
    """

    __tablename__ = "pessoa"
    __table_args__ = _TABLE_ARGS

    id: int | None = Field(default=None, primary_key=True)
    nome: str = Field(index=True, unique=True)
    ativo: bool = Field(default=True)


class Conta(SQLModel, table=True):
    """Conta-corrente, cartão de crédito, dinheiro ou outro veículo financeiro.

    Distingue cartões com o mesmo banco mas titulares diferentes
    (ex.: "Nubank Eliabe" vs "Nubank Ana"). Faturas (`fatura`)
    pertencem sempre a uma `Conta` do tipo `cartao_credito`.
    """

    __tablename__ = "conta"
    __table_args__ = _TABLE_ARGS

    id: int | None = Field(default=None, primary_key=True)
    nome: str = Field(index=True, unique=True)
    tipo: str = Field(default=TIPO_CONTA_OUTRO)
    pessoa_id: int | None = Field(default=None, foreign_key="pessoa.id")


class Categoria(SQLModel, table=True):
    """Categoria canônica de despesa ou receita.

    Seed inicial vem de `categorias.py` (despesas) + lista fixa de
    receitas. Edições futuras feitas pela UI ficam na tabela; o arquivo
    `categorias.py` continua servindo apenas como semente inicial.
    """

    __tablename__ = "categoria"
    __table_args__ = _TABLE_ARGS

    id: int | None = Field(default=None, primary_key=True)
    nome: str = Field(index=True, unique=True)
    tipo: str = Field(default=TIPO_CATEGORIA_DESPESA)
    cor: str | None = Field(default=None)


class Fatura(SQLModel, table=True):
    """Cabeçalho de uma fatura de cartão de crédito (PDF parseado).

    Equivalente à aba `Informações` do Excel atual. 1 fatura → N
    `Lancamento`s vinculados via `fatura_id`. `arquivo` é único
    (nome do PDF) — bloqueia importar a mesma fatura duas vezes.
    """

    __tablename__ = "fatura"
    __table_args__ = _TABLE_ARGS

    id: int | None = Field(default=None, primary_key=True)
    conta_id: int = Field(foreign_key="conta.id", index=True)
    arquivo: str = Field(index=True, unique=True)
    referencia_mes: str = Field(index=True)
    fechamento: date | None = Field(default=None)
    vencimento: date | None = Field(default=None)
    valor_total_declarado: Decimal | None = Field(default=None, max_digits=12, decimal_places=2)
    qtde_transacoes: int = Field(default=0)
    criado_em: datetime = Field(default_factory=_agora_utc)


class Lancamento(SQLModel, table=True):
    """Uma transação individual (despesa, receita, estorno ou transferência).

    `valor` é sempre positivo; `tipo` decide o fluxo:
      - `despesa`: sai (cartão, débito, dinheiro).
      - `receita`: entra (salário, freela, doação).
      - `estorno`: crédito do banco (devolução, cashback). Para
        contabilidade, comporta-se como uma "receita" associada a um
        cartão.
      - `transferencia`: movimentação entre contas próprias.

    `hash_dedupe` (SHA1) garante idempotência:
      - Para PDF: `sha1(data|descricao_normalizada|valor|conta_id|arquivo)`.
      - Para planilha: `sha1("planilha"|categoria|ano|mes|pessoa)`.
      - Para manual: `sha1(data|descricao|valor|conta_id|timestamp_ms)`.
    """

    __tablename__ = "lancamento"
    __table_args__ = _TABLE_ARGS

    id: int | None = Field(default=None, primary_key=True)
    data: date = Field(index=True)
    descricao: str = Field(index=True)
    valor: Decimal = Field(max_digits=12, decimal_places=2)
    tipo: str = Field(default=TIPO_LANCAMENTO_DESPESA, index=True)

    categoria_id: int | None = Field(default=None, foreign_key="categoria.id", index=True)
    conta_id: int | None = Field(default=None, foreign_key="conta.id", index=True)
    pessoa_id: int | None = Field(default=None, foreign_key="pessoa.id", index=True)
    fatura_id: int | None = Field(default=None, foreign_key="fatura.id", index=True)

    referencia_mes: str | None = Field(default=None, index=True)
    parcela_atual: int | None = Field(default=None)
    parcela_total: int | None = Field(default=None)
    cidade: str | None = Field(default=None)

    fonte: str = Field(default=FONTE_MANUAL, index=True)
    arquivo_origem: str | None = Field(default=None)
    hash_dedupe: str = Field(unique=True, index=True)
    observacao: str | None = Field(default=None)

    criado_em: datetime = Field(default_factory=_agora_utc)
    atualizado_em: datetime = Field(default_factory=_agora_utc)


class OverrideCategoria(SQLModel, table=True):
    """Override manual de categoria por descrição normalizada.

    Substitui o arquivo `categorias_usuario.json`. Mesma semântica: a
    chave é a descrição normalizada (sem acentos, lowercase, espaços
    colapsados); o valor é o nome da categoria que deve prevalecer.
    Tem precedência sobre o dicionário fixo (`categorias.py`).
    """

    __tablename__ = "override_categoria"
    __table_args__ = _TABLE_ARGS

    descricao_normalizada: str = Field(primary_key=True)
    categoria_id: int = Field(foreign_key="categoria.id", index=True)
    criado_em: datetime = Field(default_factory=_agora_utc)


ESCOPO_CASAL = "casal"
ESCOPO_PESSOAL = "pessoal"
ESCOPOS = {ESCOPO_CASAL, ESCOPO_PESSOAL}


class EscopoCategoria(SQLModel, table=True):
    """Override de escopo (casal/pessoal) por categoria."""

    __tablename__ = "escopo_categoria"
    __table_args__ = _TABLE_ARGS

    categoria_id: int = Field(foreign_key="categoria.id", primary_key=True)
    escopo: str = Field(index=True)
    criado_em: datetime = Field(default_factory=_agora_utc)


class OrcamentoMeta(SQLModel, table=True):
    """Meta de orçamento mensal — casal ou pessoal."""

    __tablename__ = "orcamento_meta"
    __table_args__ = _TABLE_ARGS

    id: int | None = Field(default=None, primary_key=True)
    referencia_mes: str = Field(index=True)
    escopo: str = Field(index=True)
    pessoa_id: int | None = Field(default=None, foreign_key="pessoa.id", index=True)
    categoria_id: int | None = Field(default=None, foreign_key="categoria.id", index=True)
    valor_limite: Decimal = Field(max_digits=12, decimal_places=2)
    criado_em: datetime = Field(default_factory=_agora_utc)
    atualizado_em: datetime = Field(default_factory=_agora_utc)


TIPO_DIVIDA_IMOVEL = "financiamento_imovel"
TIPO_DIVIDA_VEICULO = "financiamento_veiculo"
TIPO_DIVIDA_PESSOAL = "emprestimo_pessoal"
TIPO_DIVIDA_CONSIGNADO = "emprestimo_consignado"
TIPO_DIVIDA_ESTUDANTIL = "emprestimo_estudantil"
TIPO_DIVIDA_CARTAO = "cartao_credito"
TIPO_DIVIDA_CHEQUE_ESPECIAL = "cheque_especial"
TIPO_DIVIDA_OUTRO = "outro"
TIPOS_DIVIDA = {
    TIPO_DIVIDA_IMOVEL,
    TIPO_DIVIDA_VEICULO,
    TIPO_DIVIDA_PESSOAL,
    TIPO_DIVIDA_CONSIGNADO,
    TIPO_DIVIDA_ESTUDANTIL,
    TIPO_DIVIDA_CARTAO,
    TIPO_DIVIDA_CHEQUE_ESPECIAL,
    TIPO_DIVIDA_OUTRO,
}

STATUS_DIVIDA_ATIVA = "ativa"
STATUS_DIVIDA_QUITADA = "quitada"
STATUS_DIVIDA_RENEGOCIADA = "renegociada"
STATUS_DIVIDA = {
    STATUS_DIVIDA_ATIVA,
    STATUS_DIVIDA_QUITADA,
    STATUS_DIVIDA_RENEGOCIADA,
}

SISTEMA_PRICE = "price"
SISTEMA_SAC = "sac"
SISTEMA_ROTATIVO = "rotativo"
SISTEMA_OUTRO = "outro"
SISTEMAS_AMORTIZACAO = {SISTEMA_PRICE, SISTEMA_SAC, SISTEMA_ROTATIVO, SISTEMA_OUTRO}

INDEXADOR_PRE = "pre"
INDEXADOR_CDI = "cdi"
INDEXADOR_TR = "tr"
INDEXADOR_IPCA = "ipca"
INDEXADOR_OUTRO = "outro"
INDEXADORES_DIVIDA = {
    INDEXADOR_PRE,
    INDEXADOR_CDI,
    INDEXADOR_TR,
    INDEXADOR_IPCA,
    INDEXADOR_OUTRO,
}


class Divida(SQLModel, table=True):
    """Estoque de uma dívida — saldo, juros e parcela, não o fluxo mensal.

    Os lançamentos continuam em `lancamento` (o que saiu no mês). Esta
    tabela guarda o que ainda resta e a que taxa, para simular
    avalanche/snowball. Tipos são strings livres (`TIPOS_DIVIDA`); um
    valor novo não exige migration.
    """

    __tablename__ = "divida"
    __table_args__ = _TABLE_ARGS

    id: int | None = Field(default=None, primary_key=True)
    nome: str = Field(index=True)
    tipo: str = Field(default=TIPO_DIVIDA_OUTRO, index=True)
    credor: str = Field(default="")
    status: str = Field(default=STATUS_DIVIDA_ATIVA, index=True)

    saldo: Decimal = Field(max_digits=14, decimal_places=2)
    taxa_juros_aa: Decimal = Field(default=Decimal("0"), max_digits=8, decimal_places=4)
    indexador: str = Field(default=INDEXADOR_PRE)
    sistema_amortizacao: str = Field(default=SISTEMA_PRICE)
    parcela_mensal: Decimal = Field(max_digits=12, decimal_places=2)

    parcelas_totais: int | None = Field(default=None)
    parcelas_pagas: int | None = Field(default=None)
    dia_vencimento: int | None = Field(default=None)
    data_contratacao: date | None = Field(default=None)
    data_fim_prevista: date | None = Field(default=None)

    # Dados do contrato (Quadro Resumo). `saldo` é o valor informado pelo
    # banco em `saldo_em` (0 = deixar o app calcular); `parcelas_pagas` vale
    # em `parcelas_pagas_em` e avança sozinho a cada vencimento.
    valor_financiado: Decimal | None = Field(default=None, max_digits=14, decimal_places=2)
    data_primeira_parcela: date | None = Field(default=None)
    taxa_juros_am: Decimal | None = Field(default=None, max_digits=8, decimal_places=4)
    cet_am: Decimal | None = Field(default=None, max_digits=8, decimal_places=4)
    seguros_mensais: Decimal | None = Field(default=None, max_digits=12, decimal_places=2)
    saldo_em: date | None = Field(default=None)
    parcelas_pagas_em: date | None = Field(default=None)
    # Descrição do lançamento recorrente que paga esta dívida (vínculo com
    # "Detectado nos lançamentos"). Comparação sem caixa/espaços nas pontas.
    descricao_recorrente: str | None = Field(default=None)

    pessoa_id: int | None = Field(default=None, foreign_key="pessoa.id", index=True)
    categoria_id: int | None = Field(default=None, foreign_key="categoria.id", index=True)
    observacao: str | None = Field(default=None)

    criado_em: datetime = Field(default_factory=_agora_utc)
    atualizado_em: datetime = Field(default_factory=_agora_utc)
