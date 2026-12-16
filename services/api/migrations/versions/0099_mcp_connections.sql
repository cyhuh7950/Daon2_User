-- 설정 「MCP 연결」에서 사용자가 연결한 MCP(WO-N14). 인증키와 주소의 물음표 뒤는 ProviderCredentialCipher로 암호화해 저장한다.
DO $precondition$
BEGIN
  IF NOT (SELECT rolsuper FROM pg_catalog.pg_roles WHERE rolname=current_user)
    OR (SELECT count(*) FROM public.alembic_version)<>1
    OR (SELECT version_num FROM public.alembic_version)<>'0098'
    OR NOT EXISTS(SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='daon_app' AND NOT rolsuper AND NOT rolbypassrls) THEN
    RAISE EXCEPTION 'MCP_CONNECTIONS_PRECONDITION' USING ERRCODE='55000';
  END IF;
END $precondition$;

CREATE TABLE public.mcp_connections (
  tenant_id text NOT NULL,
  connection_id text NOT NULL CHECK (connection_id ~ '^mcp-[0-9a-f]{32}$'),
  owner_id text NOT NULL,
  shared boolean NOT NULL DEFAULT false,
  private_allowed boolean NOT NULL DEFAULT false,
  preset text CHECK (preset IN ('open_law')),
  name text NOT NULL CHECK (length(name) BETWEEN 1 AND 80),
  endpoint_url text NOT NULL CHECK (length(endpoint_url) BETWEEN 8 AND 2048 AND position('?' in endpoint_url)=0),
  auth_kind text NOT NULL CHECK (auth_kind IN ('none','bearer','header')),
  credential_ciphertext bytea,
  credential_nonce bytea,
  credential_version integer NOT NULL DEFAULT 0 CHECK (credential_version>=0),
  encryption_key_version integer,
  tools jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(tools)='array' AND octet_length(tools::text)<=1048576),
  status text NOT NULL CHECK (status IN ('connected','failed')),
  error_code text,
  last_checked_at timestamptz NOT NULL DEFAULT now(),
  version integer NOT NULL DEFAULT 1 CHECK (version>0),
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (connection_id),
  CHECK ((credential_ciphertext IS NULL) = (credential_nonce IS NULL)),
  CHECK (auth_kind='none' OR credential_ciphertext IS NOT NULL)
);
CREATE UNIQUE INDEX mcp_connections_owner_name ON public.mcp_connections(tenant_id,owner_id,lower(name));
CREATE UNIQUE INDEX mcp_connections_owner_preset ON public.mcp_connections(tenant_id,owner_id,preset) WHERE preset IS NOT NULL;
ALTER TABLE public.mcp_connections OWNER TO daon_app;
ALTER TABLE public.mcp_connections ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.mcp_connections FORCE ROW LEVEL SECURITY;
-- 시스템 관리자가 함께 쓰기로 연 연결은 모든 조직이 읽기만 한다(사용자마다 개인 조직이 따로 있다). 바꾸고 끊는 것은 연결한 사람만 한다.
CREATE POLICY mcp_connections_read ON public.mcp_connections FOR SELECT
  USING (nullif(current_setting('app.actor_id',true),'') IS NOT NULL AND (shared OR (tenant_id=nullif(current_setting('app.tenant_id',true),'') AND owner_id=current_setting('app.actor_id',true))));
CREATE POLICY mcp_connections_insert ON public.mcp_connections FOR INSERT
  WITH CHECK (tenant_id=nullif(current_setting('app.tenant_id',true),'') AND owner_id=nullif(current_setting('app.actor_id',true),''));
CREATE POLICY mcp_connections_update ON public.mcp_connections FOR UPDATE
  USING (tenant_id=nullif(current_setting('app.tenant_id',true),'') AND owner_id=nullif(current_setting('app.actor_id',true),''))
  WITH CHECK (tenant_id=nullif(current_setting('app.tenant_id',true),'') AND owner_id=nullif(current_setting('app.actor_id',true),''));
CREATE POLICY mcp_connections_delete ON public.mcp_connections FOR DELETE
  USING (tenant_id=nullif(current_setting('app.tenant_id',true),'') AND owner_id=nullif(current_setting('app.actor_id',true),''));
REVOKE ALL ON TABLE public.mcp_connections FROM PUBLIC;
GRANT SELECT,INSERT,UPDATE,DELETE ON public.mcp_connections TO daon_app;

-- MCP로 가져온 공개 법령은 내 정보를 밖으로 보내는 일이 아니다. 알림 함수에서 외부 전송 정책 조건만 빼고,
-- 로그인·역할·노트북 소유·연결 상태·원문 해시 검사는 그대로 둔다. 본문이 예상과 다르면 아무것도 바꾸지 않고 멈춘다.
DO $law$
DECLARE
  target record; body text; changed text;
BEGIN
  FOR target IN SELECT * FROM (VALUES
      ('public.enqueue_studio_notification(text,text,text)','IF v_notification_organization_policy IS NULL.*?THEN','IF false THEN'),
      ('public.enqueue_completed_notification(text,text)','IF v_org_policy IS NULL.*?THEN','IF false THEN'),
      ('public.current_completed_notification_target(text)','IF v_org_policy IS NULL.*?THEN','IF false THEN'),
      ('public.current_studio_notification_version(text)','IF v_notification_organization_policy IS NULL.*?THEN','IF false THEN'),
      ('public.current_studio_notice_notification_target(text)','allowed:=allowed AND organization_policy IS NOT NULL.*?''organization_admin''\)\);','allowed:=allowed AND role IS NOT NULL;'),
      ('public.source_access_notification_access(text,text)','IF org_policy IS NULL.*?THEN','IF effective_role IS NULL THEN')
    ) AS t(signature,pattern,replacement)
  LOOP
    body:=pg_catalog.pg_get_functiondef(target.signature::regprocedure);
    IF (SELECT count(*) FROM pg_catalog.regexp_matches(body,target.pattern,'g'))<>1 THEN
      RAISE EXCEPTION 'MCP_CONNECTIONS_LAW_FUNCTION_UNEXPECTED %',target.signature USING ERRCODE='55000';
    END IF;
    changed:=pg_catalog.regexp_replace(body,target.pattern,target.replacement);
    IF position('www.law.go.kr' in body)=0 OR position('www.law.go.kr' in changed)<>0 THEN
      RAISE EXCEPTION 'MCP_CONNECTIONS_LAW_FUNCTION_UNEXPECTED %',target.signature USING ERRCODE='55000';
    END IF;
    EXECUTE changed;
  END LOOP;
END $law$;
