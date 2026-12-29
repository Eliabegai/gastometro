"""divida: vínculo com lançamento recorrente

Revision ID: f5c2d8a71e04
Revises: e3a1f7c50d16
Create Date: 2026-12-29

"""
from typing import Sequence, Union

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = "f5c2d8a71e04"
down_revision: Union[str, Sequence[str], None] = "e3a1f7c50d16"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("divida", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "descricao_recorrente", sqlmodel.sql.sqltypes.AutoString(), nullable=True
            )
        )


def downgrade() -> None:
    with op.batch_alter_table("divida", schema=None) as batch_op:
        batch_op.drop_column("descricao_recorrente")
