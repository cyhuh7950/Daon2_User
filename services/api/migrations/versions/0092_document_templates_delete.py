"""문서 템플릿 완전 지우기(WO-N11 ③ 작업 1). daon_app에 document_templates DELETE 권한을 더한다."""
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
    op.execute("""
    DO $$ BEGIN
      IF NOT (SELECT rolsuper FROM pg_catalog.pg_roles WHERE rolname=current_user)
        OR (SELECT count(*) FROM public.alembic_version)<>1
        OR (SELECT version_num FROM public.alembic_version)<>'0092' THEN
        RAISE EXCEPTION 'DOCUMENT_TEMPLATES_DELETE_DOWN_PRECONDITION' USING ERRCODE='55000'; END IF;
    END $$;
    REVOKE DELETE ON TABLE public.document_templates FROM daon_app;
    """)
