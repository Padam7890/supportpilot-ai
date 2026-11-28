"""Record which chunker version produced each knowledge document's chunks.

Additive and non-destructive: existing rows get version 1 (the previous chunker), so
the worker can re-chunk them in the background without taking documents offline.
"""

import sqlalchemy as sa
from alembic import op

revision = "0078_document_chunker_version"
down_revision = "0077_widget_test_ticket_source"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "knowledge_documents",
        sa.Column("chunker_version", sa.SmallInteger(), nullable=False, server_default="1"),
    )
    op.create_check_constraint(
        "ck_knowledge_documents_chunker_version", "knowledge_documents", "chunker_version >= 1",
    )


def downgrade() -> None:
    op.drop_constraint("ck_knowledge_documents_chunker_version", "knowledge_documents", type_="check")
    op.drop_column("knowledge_documents", "chunker_version")
