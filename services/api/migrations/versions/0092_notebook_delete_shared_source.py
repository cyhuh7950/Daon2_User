"""노트북 삭제가 공유 Source 때문에 막히지 않게 한다(F8-08에서 발견). superuser로 실행한다."""
from pathlib import Path
from alembic import op

revision = '0092'
down_revision = '0091'
branch_labels = None
depends_on = None


def upgrade():
    op.get_bind().execution_options(no_parameters=True).exec_driver_sql(
        Path(__file__).with_suffix('.sql').read_text(encoding='utf-8'))


def downgrade():
    op.get_bind().execution_options(no_parameters=True).exec_driver_sql(
        Path(__file__).with_name('0092_notebook_delete_shared_source_downgrade.sql').read_text(encoding='utf-8'))
