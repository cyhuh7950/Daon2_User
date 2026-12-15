-- 0097: 노트북 영구 삭제 때 지울 파일을 적어 두고 끝까지 다시 지운다.
-- 전에는 파일 목록이 메모리에만 있어, 저장소 오류나 재시작 때 파일이 남아도 다시 찾을 수 없었다.
CREATE TABLE public.notebook_deletion_objects (
  tenant_id text NOT NULL,
  workspace_id text NOT NULL,
  request_id text NOT NULL,
  object_key text NOT NULL CHECK (object_key <> ''),
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id,workspace_id,request_id,object_key),
  FOREIGN KEY (tenant_id,workspace_id,request_id)
    REFERENCES public.notebook_deletion_requests(tenant_id,workspace_id,request_id)
);
ALTER TABLE public.notebook_deletion_objects ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.notebook_deletion_objects FORCE ROW LEVEL SECURITY;
CREATE POLICY notebook_deletion_object_scope ON public.notebook_deletion_objects TO daon_app USING (
  tenant_id=nullif(current_setting('app.tenant_id',true),'')
  AND workspace_id=nullif(current_setting('app.workspace_id',true),'')
) WITH CHECK (
  tenant_id=nullif(current_setting('app.tenant_id',true),'')
  AND workspace_id=nullif(current_setting('app.workspace_id',true),'')
);
REVOKE ALL ON public.notebook_deletion_objects FROM PUBLIC;
GRANT SELECT,INSERT,DELETE ON public.notebook_deletion_objects TO daon_app;

-- 다음에 다시 시도할 시각. 비어 있으면 요청한 지 1분 뒤부터 대상이다.
ALTER TABLE public.notebook_deletion_requests ADD COLUMN next_attempt_at timestamptz;
GRANT UPDATE(next_attempt_at) ON public.notebook_deletion_requests TO daon_app;

-- 전의 재개 함수는 소유자가 daon_app이라 작업공간 격리 규칙에 걸려 늘 0건이었다.
DROP FUNCTION public.claim_notebook_deletion_startup();

-- 0008·0066의 작업 찾기 함수처럼 설치 관리자가 소유하고, 끝나지 않은 요청의 식별자만 돌려준다.
CREATE FUNCTION public.due_notebook_deletions(batch_limit integer)
RETURNS TABLE(tenant_id text, workspace_id text, actor_id text, request_id text)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
  IF batch_limit IS NULL OR batch_limit NOT BETWEEN 1 AND 100 THEN
    RAISE EXCEPTION 'NOTEBOOK_DELETION_BATCH_INVALID' USING ERRCODE='22023';
  END IF;
  RETURN QUERY
    SELECT r.tenant_id,r.workspace_id,r.actor_id,r.request_id
      FROM public.notebook_deletion_requests r
     WHERE r.state IN ('accepted','deleting')
       AND coalesce(r.next_attempt_at,r.requested_at+interval '1 minute')<=now()
     ORDER BY coalesce(r.next_attempt_at,r.requested_at+interval '1 minute'),r.request_id
     LIMIT batch_limit;
END $$;
ALTER FUNCTION public.due_notebook_deletions(integer) OWNER TO CURRENT_USER;
REVOKE ALL ON FUNCTION public.due_notebook_deletions(integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.due_notebook_deletions(integer) TO daon_app;
