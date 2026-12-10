"""스튜디오 삽화(디자인 3단계). 그림 모델 능력 보정과 사용자 그림 설정·조직 그림 상한 표를 만든다. superuser로 실행한다."""
from pathlib import Path
from alembic import op

revision = '0093'
down_revision = '0092'
branch_labels = None
depends_on = None


def upgrade():
    op.get_bind().execution_options(no_parameters=True).exec_driver_sql(
        Path(__file__).with_suffix('.sql').read_text(encoding='utf-8'))


def downgrade():
    op.get_bind().execution_options(no_parameters=True).exec_driver_sql(
        Path(__file__).with_name('0093_studio_illustrations_downgrade.sql').read_text(encoding='utf-8'))
