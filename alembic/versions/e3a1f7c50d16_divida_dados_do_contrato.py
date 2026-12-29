"""divida: dados do contrato e datas de referência

Acrescenta valor financiado, 1ª parcela, juros e CET mensais, seguros e as
datas em que saldo e parcelas pagas foram informados. Preenche
`taxa_juros_am` a partir da taxa anual existente (conversão efetiva) e usa a
data da última edição como referência de saldo e parcelas pagas.

Revision ID: e3a1f7c50d16
Revises: c9d5e8a14b22
Create Date: 2026-12-29

"""
from decimal import Decimal
from typing import Sequence, Union
from datetime import date, datetime

import sqlalchemy as sa
from alembic import op

revision: str = "e3a1f7c50d16"
down_revision: Union[str, Sequence[str], None] = "c9d5e8a14b22"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("divida", schema=None) as batch_op:
        batch_op.add_column(sa.Column("valor_financiado", sa.Numeric(14, 2), nullable=True))
        batch_op.add_column(sa.Column("data_primeira_parcela", sa.Date(), nullable=True))
        batch_op.add_column(sa.Column("taxa_juros_am", sa.Numeric(8, 4), nullable=True))
        batch_op.add_column(sa.Column("cet_am", sa.Numeric(8, 4), nullable=True))
        batch_op.add_column(sa.Column("seguros_mensais", sa.Numeric(12, 2), nullable=True))
        batch_op.add_column(sa.Column("saldo_em", sa.Date(), nullable=True))
        batch_op.add_column(sa.Column("parcelas_pagas_em", sa.Date(), nullable=True))

    divida = sa.table(
        "divida",
        sa.column("id", sa.Integer),
        sa.column("taxa_juros_aa", sa.Numeric(8, 4)),
        sa.column("atualizado_em", sa.DateTime),
        sa.column("taxa_juros_am", sa.Numeric(8, 4)),
        sa.column("saldo_em", sa.Date),
        sa.column("parcelas_pagas_em", sa.Date),
    )
    conn = op.get_bind()
    linhas = conn.execute(
        sa.select(divida.c.id, divida.c.taxa_juros_aa, divida.c.atualizado_em)
    ).fetchall()
    for id_, taxa_aa, atualizado in linhas:
        anual = max(float(taxa_aa or 0), 0.0) / 100.0
        mensal = ((1.0 + anual) ** (1.0 / 12.0) - 1.0) * 100.0
        if isinstance(atualizado, datetime):
            ref = atualizado.date()
        elif isinstance(atualizado, date):
            ref = atualizado
        else:
            ref = date.today()
        conn.execute(
            divida.update()
            .where(divida.c.id == id_)
            .values(
                taxa_juros_am=Decimal(f"{mensal:.4f}"),
                saldo_em=ref,
                parcelas_pagas_em=ref,
            )
        )


def downgrade() -> None:
    with op.batch_alter_table("divida", schema=None) as batch_op:
        batch_op.drop_column("parcelas_pagas_em")
        batch_op.drop_column("saldo_em")
        batch_op.drop_column("seguros_mensais")
        batch_op.drop_column("cet_am")
        batch_op.drop_column("taxa_juros_am")
        batch_op.drop_column("data_primeira_parcela")
        batch_op.drop_column("valor_financiado")
