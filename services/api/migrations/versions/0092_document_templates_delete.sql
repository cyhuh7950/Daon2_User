-- WO-N11 ③ 작업 1: 템플릿 완전 지우기·노트북 지우기 연쇄를 위해 daon_app에 DELETE 권한만 더한다. 표·정책은 바꾸지 않는다.
DO $precondition$
BEGIN
  IF NOT (SELECT rolsuper FROM pg_catalog.pg_roles WHERE rolname=current_user)
    OR (SELECT count(*) FROM public.alembic_version)<>1
    OR (SELECT version_num FROM public.alembic_version)<>'0091'
    OR NOT EXISTS(SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='daon_app' AND NOT rolsuper AND NOT rolbypassrls) THEN
    RAISE EXCEPTION 'DOCUMENT_TEMPLATES_DELETE_PRECONDITION' USING ERRCODE='55000';
  END IF;
END $precondition$;

GRANT DELETE ON TABLE public.document_templates TO daon_app;
