"""사용자가 설정에서 연결하는 MCP 등록부를 더하고, 법령 자료 알림에서 외부 전송 정책 조건을 뺀다(WO-N14). superuser로 실행한다."""
import re
from pathlib import Path
from alembic import op

revision = '0099'
down_revision = '0098'
branch_labels = None
depends_on = None

LAW_FUNCTIONS = ('enqueue_studio_notification', 'enqueue_completed_notification', 'current_completed_notification_target',
                 'current_studio_notification_version', 'current_studio_notice_notification_target', 'source_access_notification_access')


def previous_functions() -> str:
    """0069에 적힌 원래 함수 본문. 되돌릴 때 그대로 다시 만든다."""
    source = Path(__file__).with_name('0069_notification_inbox.sql').read_text(encoding='utf-8')
    found = []
    for name in LAW_FUNCTIONS:
        match = re.search(r'^CREATE FUNCTION public\.' + name + r'\(.*?^END \$\$;', source, re.S | re.M)
        if match is None:
            raise RuntimeError('MCP_CONNECTIONS_DOWNGRADE_SOURCE_MISSING')
        found.append(match.group(0).replace('CREATE FUNCTION', 'CREATE OR REPLACE FUNCTION', 1))
    return '\n'.join(found)


def upgrade():
    op.get_bind().execution_options(no_parameters=True).exec_driver_sql(
        Path(__file__).with_suffix('.sql').read_text(encoding='utf-8'))


def downgrade():
    connection = op.get_bind().execution_options(no_parameters=True)
    connection.exec_driver_sql(previous_functions())
    connection.exec_driver_sql('DROP TABLE public.mcp_connections')
