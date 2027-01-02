"""What a second router makes of a trail's line

Revision ID: b7e2d91c4a38
Revises: d9a3f1c6e572
Create Date: 2027-01-02

"""

from typing import Sequence, Union

from alembic import op

revision: str = "b7e2d91c4a38"
down_revision: Union[str, None] = "d9a3f1c6e572"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # An import may have added it already, before the server that has this
    op.execute(
        "ALTER TABLE canonical_routes ADD COLUMN IF NOT EXISTS second_opinion JSON"
    )


def downgrade() -> None:
    op.drop_column("canonical_routes", "second_opinion")
