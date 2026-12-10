"""노트북 삭제가 남은 재색인 요청과 연결 안 된 새 판에 막히지 않게 한다. superuser로 실행한다."""
from pathlib import Path
from alembic import op

revision = '0094'
down_revision = '0093'
branch_labels = None
depends_on = None


def upgrade():
    op.get_bind().execution_options(no_parameters=True).exec_driver_sql(
        Path(__file__).with_suffix('.sql').read_text(encoding='utf-8'))


def downgrade():
    op.get_bind().execution_options(no_parameters=True).exec_driver_sql(
        Path(__file__).with_name('0094_notebook_delete_leftovers_downgrade.sql').read_text(encoding='utf-8'))
