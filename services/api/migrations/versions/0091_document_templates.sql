-- WO-N11 ③-0 문서 템플릿 저장소. 기존 테이블의 데이터·함수는 바꾸지 않는다. DB 함수·트리거 없음.
-- 조직 템플릿은 workspace_id 자리에 'org-templates'를 쓴다(조직 작성 템플릿 'authoring-templates'와 같은 관례).
-- 템플릿 파일 바이트는 객체 저장소 영역 template({tenant}/{workspace}/template/{object_id})에 두고 sha256·크기를 함께 적는다.
DO $precondition$
BEGIN
  IF NOT (SELECT rolsuper FROM pg_catalog.pg_roles WHERE rolname=current_user)
    OR (SELECT count(*) FROM public.alembic_version)<>1
    OR (SELECT version_num FROM public.alembic_version)<>'0090'
    OR NOT EXISTS(SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='daon_app' AND NOT rolsuper AND NOT rolbypassrls) THEN
    RAISE EXCEPTION 'DOCUMENT_TEMPLATES_PRECONDITION' USING ERRCODE='55000';
  END IF;
END $precondition$;

CREATE TABLE public.document_templates (
  tenant_id text NOT NULL,
  workspace_id text NOT NULL,
  template_id text NOT NULL CHECK (template_id ~ '^dt-[0-9a-f]{32}$'),
  scope text NOT NULL CHECK (scope IN ('org','workspace')),
  format text NOT NULL CHECK (format IN ('pptx','docx')),
  name text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 300),
  origin text NOT NULL CHECK (origin IN ('upload','generated')),
  source_version_id text NULL,
  source_sha256 text NULL CHECK (source_sha256 IS NULL OR source_sha256 ~ '^[0-9a-f]{64}$'),
  object_key text NOT NULL CHECK (char_length(object_key) BETWEEN 1 AND 512),
  sha256 text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
  byte_size bigint NOT NULL CHECK (byte_size BETWEEN 1 AND 26214400),
  info_json jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(info_json)='object' AND octet_length(info_json::text)<=16384),
  is_org_default boolean NOT NULL DEFAULT false,
  created_by text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  deleted_at timestamptz NULL,
  PRIMARY KEY (tenant_id,template_id),
  CHECK ((scope='org')=(workspace_id='org-templates')),
  CHECK (NOT is_org_default OR (scope='org' AND deleted_at IS NULL)),
  CHECK (origin<>'generated' OR source_sha256 IS NOT NULL)
);
CREATE UNIQUE INDEX document_templates_org_default_uniq ON public.document_templates(tenant_id,format)
  WHERE scope='org' AND is_org_default AND deleted_at IS NULL;
CREATE UNIQUE INDEX document_templates_generated_uniq ON public.document_templates(tenant_id,workspace_id,format,source_sha256)
  WHERE origin='generated' AND deleted_at IS NULL;
CREATE INDEX document_templates_workspace_idx ON public.document_templates(tenant_id,workspace_id,created_at);
ALTER TABLE public.document_templates OWNER TO daon_app;
ALTER TABLE public.document_templates ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.document_templates FORCE ROW LEVEL SECURITY;
-- 읽기: 같은 테넌트의 조직 템플릿 + 지금 작업공간의 템플릿. 쓰기: 지금 작업공간(조직은 'org-templates') 행만.
CREATE POLICY document_templates_scope ON public.document_templates
  USING (tenant_id=nullif(current_setting('app.tenant_id',true),'')
    AND (workspace_id=nullif(current_setting('app.workspace_id',true),'') OR (scope='org' AND workspace_id='org-templates')))
  WITH CHECK (tenant_id=nullif(current_setting('app.tenant_id',true),'') AND workspace_id=nullif(current_setting('app.workspace_id',true),''));
CREATE POLICY document_templates_worker ON public.document_templates FOR SELECT
  USING (tenant_id=nullif(current_setting('app.tenant_id',true),'') AND current_setting('app.capability',true)='studio_v2.worker');
REVOKE ALL ON TABLE public.document_templates FROM PUBLIC;
GRANT SELECT,INSERT,UPDATE ON public.document_templates TO daon_app;
