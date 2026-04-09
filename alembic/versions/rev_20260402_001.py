"""
Add llm_providers table and tasks.agent_used column.
"""

from alembic import op
import sqlalchemy as sa


revision = "20260402_001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())

    if "users" not in existing_tables:
        op.create_table(
            "users",
            sa.Column("user_id", sa.String(), nullable=False),
            sa.Column("name", sa.String(), nullable=False),
            sa.Column("email", sa.String(), nullable=False),
            sa.Column("tier", sa.String(), nullable=False, server_default="free"),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.PrimaryKeyConstraint("user_id"),
            sa.UniqueConstraint("email"),
        )
        existing_tables.add("users")

    if "api_keys" not in existing_tables:
        op.create_table(
            "api_keys",
            sa.Column("key_id", sa.String(), nullable=False),
            sa.Column("user_id", sa.String(), nullable=False),
            sa.Column("key_hash", sa.String(), nullable=False),
            sa.Column("key_preview", sa.String(), nullable=False),
            sa.Column("runs_used", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("runs_limit", sa.Integer(), nullable=False, server_default="100"),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("billing_period_start", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.ForeignKeyConstraint(["user_id"], ["users.user_id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("key_id"),
            sa.UniqueConstraint("key_hash"),
        )
        existing_tables.add("api_keys")

    if "runs" not in existing_tables:
        op.create_table(
            "runs",
            sa.Column("run_id", sa.String(), nullable=False),
            sa.Column("user_id", sa.String(), nullable=True),
            sa.Column("task", sa.Text(), nullable=False),
            sa.Column("status", sa.String(), nullable=False),
            sa.Column("webhook_url", sa.Text(), nullable=True),
            sa.Column("final_output", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
            sa.ForeignKeyConstraint(["user_id"], ["users.user_id"], ondelete="SET NULL"),
            sa.PrimaryKeyConstraint("run_id"),
        )
        existing_tables.add("runs")

    if "tasks" not in existing_tables:
        op.create_table(
            "tasks",
            sa.Column("id", sa.String(), nullable=False),
            sa.Column("run_id", sa.String(), nullable=False),
            sa.Column("name", sa.Text(), nullable=False),
            sa.Column("depends_on", sa.JSON(), nullable=False, server_default=sa.text("'[]'::json")),
            sa.Column("assign_to", sa.String(), nullable=False),
            sa.Column("state", sa.String(), nullable=False, server_default="pending"),
            sa.Column("retries", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("agent_used", sa.String(), nullable=True),
            sa.Column("output", sa.Text(), nullable=True),
            sa.Column("error", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.ForeignKeyConstraint(["run_id"], ["runs.run_id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id", "run_id"),
        )
        existing_tables.add("tasks")

    if "llm_providers" not in existing_tables:
        op.create_table(
            "llm_providers",
            sa.Column("provider_id", sa.String(), nullable=False),
            sa.Column("user_id", sa.String(), nullable=False),
            sa.Column("provider", sa.String(), nullable=False),
            sa.Column("api_key_enc", sa.Text(), nullable=False),
            sa.Column("key_preview", sa.String(), nullable=False),
            sa.Column("model", sa.String(), nullable=True),
            sa.Column("base_url", sa.Text(), nullable=True),
            sa.Column("label", sa.String(), nullable=False),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.ForeignKeyConstraint(["user_id"], ["users.user_id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("provider_id"),
        )

    task_columns = {column["name"] for column in inspector.get_columns("tasks")}
    if "agent_used" not in task_columns:
        with op.batch_alter_table("tasks") as batch_op:
            batch_op.add_column(sa.Column("agent_used", sa.String(), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())

    if "tasks" in existing_tables:
        task_columns = {column["name"] for column in inspector.get_columns("tasks")}
        if "agent_used" in task_columns:
            with op.batch_alter_table("tasks") as batch_op:
                batch_op.drop_column("agent_used")

    if "llm_providers" in existing_tables:
        op.drop_table("llm_providers")
    if "tasks" in existing_tables:
        op.drop_table("tasks")
    if "runs" in existing_tables:
        op.drop_table("runs")
    if "api_keys" in existing_tables:
        op.drop_table("api_keys")
    if "users" in existing_tables:
        op.drop_table("users")

