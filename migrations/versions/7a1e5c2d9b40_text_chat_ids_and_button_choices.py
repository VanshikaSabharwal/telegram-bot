"""text chat ids and button choices

WhatsApp ids are text ("919876543210@c.us", "1203...@g.us"), so every chat, sender and
update id becomes a string. Telegram's numbers fit the same columns as text. Adds the
table that maps numbered replies ("1 = Approve") back to button data.

Revision ID: 7a1e5c2d9b40
Revises: 325172f07dc1
Create Date: 2026-11-06 12:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '7a1e5c2d9b40'
down_revision: Union[str, Sequence[str], None] = '325172f07dc1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

COLUMNS = [
    ("people", "telegram_user_id", 100),
    ("people", "chat_id", 100),
    ("groups", "chat_id", 100),
    ("events", "update_id", 200),
    ("events", "chat_id", 100),
    ("events", "message_id", 200),
    ("events", "from_user_id", 100),
    ("outbox", "chat_id", 100),
]


def upgrade() -> None:
    for table, column, length in COLUMNS:
        op.alter_column(table, column, type_=sa.String(length), existing_type=sa.BigInteger(),
                        postgresql_using=f"{column}::text")
    op.create_table(
        "button_choices",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("chat_id", sa.String(100), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("data", sa.String(200), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_button_choices_chat_id", "button_choices", ["chat_id"])


def downgrade() -> None:
    op.drop_index("ix_button_choices_chat_id", table_name="button_choices")
    op.drop_table("button_choices")
    # Only works while every id is still a Telegram number.
    for table, column, _ in COLUMNS:
        op.alter_column(table, column, type_=sa.BigInteger(), existing_type=sa.String(),
                        postgresql_using=f"{column}::bigint")
