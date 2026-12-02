"""Desconto por quantidade ("leve 5 itens, ganhe 5% no carrinho")

Revision ID: b2c3d4e5f6a8
Revises: a1c2e3f4b5d6
"""
from alembic import op
import sqlalchemy as sa

revision = 'b2c3d4e5f6a8'
down_revision = 'a1c2e3f4b5d6'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'desconto_quantidade',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('nome', sa.String(length=80), nullable=False),
        sa.Column('minimo_itens', sa.Integer(), nullable=False),
        sa.Column('percentual', sa.Float(), nullable=False),
        sa.Column('acumula', sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column('com_cupom', sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column('ativo', sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column('no_pdv', sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column('na_loja', sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column('inicio', sa.Date(), nullable=True),
        sa.Column('fim', sa.Date(), nullable=True),
        sa.Column('criado_em', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    for tabela in ('venda', 'pedido'):
        with op.batch_alter_table(tabela, schema=None) as batch_op:
            batch_op.add_column(sa.Column('desconto_qtd_id', sa.Integer(), nullable=True))
            batch_op.add_column(sa.Column('desconto_qtd', sa.Float(), nullable=True))
            batch_op.create_index(f'ix_{tabela}_desconto_qtd_id', ['desconto_qtd_id'])
            batch_op.create_foreign_key(f'fk_{tabela}_desconto_qtd', 'desconto_quantidade', ['desconto_qtd_id'], ['id'])


def downgrade():
    for tabela in ('pedido', 'venda'):
        with op.batch_alter_table(tabela, schema=None) as batch_op:
            batch_op.drop_constraint(f'fk_{tabela}_desconto_qtd', type_='foreignkey')
            batch_op.drop_index(f'ix_{tabela}_desconto_qtd_id')
            batch_op.drop_column('desconto_qtd')
            batch_op.drop_column('desconto_qtd_id')
    op.drop_table('desconto_quantidade')
