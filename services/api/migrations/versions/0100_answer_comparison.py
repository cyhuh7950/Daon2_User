"""관리자 화면 「답변 비교」의 표 네 개를 더한다(WO-N18). superuser로 실행한다. 되돌리면 네 표의 자료는 지워진다."""
from pathlib import Path
from alembic import op

revision = '0100'
down_revision = '0099'
branch_labels = None
depends_on = None


def upgrade():
    op.get_bind().execution_options(no_parameters=True).exec_driver_sql(
        Path(__file__).with_suffix('.sql').read_text(encoding='utf-8'))


def downgrade():
    for name in ('marks', 'results', 'runs', 'sets'):
        op.execute(f'DROP TABLE public.answer_comparison_{name}')
