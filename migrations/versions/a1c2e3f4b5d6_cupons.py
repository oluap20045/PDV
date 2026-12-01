"""Cupons de desconto (PDV e loja) e registro de uso

Revision ID: a1c2e3f4b5d6
Revises: c3d4e5f6a7b9
Create Date: 2026-12-01 10:00:00

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'a1c2e3f4b5d6'
down_revision = 'c3d4e5f6a7b9'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'cupom',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('codigo', sa.String(length=20), nullable=False),
        sa.Column('descricao', sa.String(length=120), nullable=True),
        sa.Column('tipo', sa.String(length=10), nullable=False, server_default='percentual'),
        sa.Column('valor', sa.Float(), nullable=False),
        sa.Column('minimo', sa.Float(), nullable=False, server_default='0'),
        sa.Column('inicio', sa.Date(), nullable=True),
        sa.Column('fim', sa.Date(), nullable=True),
        sa.Column('ativo', sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column('no_pdv', sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column('na_loja', sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column('acumula', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('limite_total', sa.Integer(), nullable=True),
        sa.Column('limite_cliente', sa.Integer(), nullable=True),
        sa.Column('criado_em', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('codigo', name='uq_cupom_codigo'),
    )
    op.create_table(
        'cupom_uso',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('cupom_id', sa.Integer(), nullable=False),
        sa.Column('cliente_id', sa.Integer(), nullable=True),
        sa.Column('pedido_id', sa.Integer(), nullable=True),
        sa.Column('venda_id', sa.Integer(), nullable=True),
        sa.Column('desconto', sa.Float(), nullable=False, server_default='0'),
        sa.Column('data', sa.DateTime(), nullable=False),
        sa.Column('cancelado', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.ForeignKeyConstraint(['cupom_id'], ['cupom.id'], name='fk_cupom_uso_cupom'),
        sa.ForeignKeyConstraint(['cliente_id'], ['cliente.id'], name='fk_cupom_uso_cliente'),
        sa.ForeignKeyConstraint(['pedido_id'], ['pedido.id'], name='fk_cupom_uso_pedido'),
        sa.ForeignKeyConstraint(['venda_id'], ['venda.id'], name='fk_cupom_uso_venda'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_cupom_uso_cupom_id', 'cupom_uso', ['cupom_id'])
    op.create_index('ix_cupom_uso_cliente_id', 'cupom_uso', ['cliente_id'])
    op.create_index('ix_cupom_uso_pedido_id', 'cupom_uso', ['pedido_id'])
    op.create_index('ix_cupom_uso_venda_id', 'cupom_uso', ['venda_id'])
    for tabela in ('venda', 'pedido'):
        with op.batch_alter_table(tabela, schema=None) as batch_op:
            batch_op.add_column(sa.Column('cupom_id', sa.Integer(), nullable=True))
            batch_op.add_column(sa.Column('desconto_cupom', sa.Float(), nullable=True))
            batch_op.create_index(f'ix_{tabela}_cupom_id', ['cupom_id'])
            batch_op.create_foreign_key(f'fk_{tabela}_cupom', 'cupom', ['cupom_id'], ['id'])


def downgrade():
    for tabela in ('pedido', 'venda'):
        with op.batch_alter_table(tabela, schema=None) as batch_op:
            batch_op.drop_constraint(f'fk_{tabela}_cupom', type_='foreignkey')
            batch_op.drop_index(f'ix_{tabela}_cupom_id')
            batch_op.drop_column('desconto_cupom')
            batch_op.drop_column('cupom_id')
    # apagar a tabela leva os índices junto (MariaDB não apaga índice usado por chave estrangeira)
    op.drop_table('cupom_uso')
    op.drop_table('cupom')
