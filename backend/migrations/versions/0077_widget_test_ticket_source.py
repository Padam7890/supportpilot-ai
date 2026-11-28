"""Allow clearly marked test chats to create Inbox tickets."""

from alembic import op

revision = "0077_widget_test_ticket_source"
down_revision = "0076_merge_topic_and_gaps"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("ck_tickets_source", "tickets", type_="check")
    op.create_check_constraint(
        "ck_tickets_source",
        "tickets",
        "source IN ('manual', 'shopify_widget', 'shopify_widget_test', 'integration')",
    )


def downgrade() -> None:
    op.execute(
        """DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM tickets WHERE source = 'shopify_widget_test') THEN
            RAISE EXCEPTION 'Cannot downgrade while widget test tickets exist';
        END IF;
        END $$;"""
    )
    op.drop_constraint("ck_tickets_source", "tickets", type_="check")
    op.create_check_constraint(
        "ck_tickets_source",
        "tickets",
        "source IN ('manual', 'shopify_widget', 'integration')",
    )
