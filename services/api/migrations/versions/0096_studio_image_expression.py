"""사용자 그림 설정에 표현 방식(기본형/기본형+그림)과 그림 모델 열을 더한다. superuser로 실행한다."""
from pathlib import Path
from alembic import op

revision = '0096'
down_revision = '0095'
branch_labels = None
depends_on = None


def upgrade():
    op.get_bind().execution_options(no_parameters=True).exec_driver_sql(
        Path(__file__).with_suffix('.sql').read_text(encoding='utf-8'))


def downgrade():
    op.get_bind().execution_options(no_parameters=True).exec_driver_sql(
        Path(__file__).with_name('0096_studio_image_expression_downgrade.sql').read_text(encoding='utf-8'))
