"""노트북 삭제 때 지울 파일을 적어 두고 끝까지 다시 지운다. superuser로 실행한다."""
from pathlib import Path
from alembic import op

revision = '0097'
down_revision = '0096'
branch_labels = None
depends_on = None


def upgrade():
    op.get_bind().execution_options(no_parameters=True).exec_driver_sql(
        Path(__file__).with_suffix('.sql').read_text(encoding='utf-8'))


def downgrade():
    op.get_bind().execution_options(no_parameters=True).exec_driver_sql(
        Path(__file__).with_name('0097_notebook_deletion_files_downgrade.sql').read_text(encoding='utf-8'))
