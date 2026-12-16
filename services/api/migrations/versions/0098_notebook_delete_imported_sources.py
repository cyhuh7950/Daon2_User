"""웹·법령을 가져온 노트북도 원문 파일까지 지운다. superuser로 실행한다."""
from pathlib import Path
from alembic import op

revision = '0098'
down_revision = '0097'
branch_labels = None
depends_on = None


def upgrade():
    op.get_bind().execution_options(no_parameters=True).exec_driver_sql(
        Path(__file__).with_suffix('.sql').read_text(encoding='utf-8'))


def downgrade():
    op.get_bind().execution_options(no_parameters=True).exec_driver_sql(
        Path(__file__).with_name('0098_notebook_delete_imported_sources_downgrade.sql').read_text(encoding='utf-8'))
