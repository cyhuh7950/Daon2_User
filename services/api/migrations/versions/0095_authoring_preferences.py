"""사용자 「자료 작성」 설정(근거 없을 때 계속/멈춤). superuser로 실행한다."""
from pathlib import Path
from alembic import op

revision = '0095'
down_revision = '0094'
branch_labels = None
depends_on = None


def upgrade():
    op.get_bind().execution_options(no_parameters=True).exec_driver_sql(
        Path(__file__).with_suffix('.sql').read_text(encoding='utf-8'))


def downgrade():
    op.get_bind().execution_options(no_parameters=True).exec_driver_sql(
        Path(__file__).with_name('0095_authoring_preferences_downgrade.sql').read_text(encoding='utf-8'))
