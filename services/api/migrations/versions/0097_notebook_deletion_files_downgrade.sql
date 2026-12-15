-- 아직 못 지운 파일이 있으면 목록을 잃지 않도록 되돌리지 않는다.
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM public.notebook_deletion_objects) THEN
    RAISE EXCEPTION 'NOTEBOOK_DELETION_FILES_PENDING' USING ERRCODE='55000';
  END IF;
END $$;
DROP FUNCTION public.due_notebook_deletions(integer);
ALTER TABLE public.notebook_deletion_requests DROP COLUMN next_attempt_at;
DROP TABLE public.notebook_deletion_objects;
CREATE OR REPLACE FUNCTION claim_notebook_deletion_startup()
RETURNS TABLE(tenant_id text, workspace_id text, actor_id text, request_id text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
BEGIN
  RETURN QUERY
  WITH candidates AS (
    SELECT r.request_id, r.tenant_id, r.workspace_id, r.actor_id
      FROM notebook_deletion_requests r
     WHERE r.state IN ('accepted','deleting')
     ORDER BY r.requested_at, r.request_id
     FOR UPDATE SKIP LOCKED
     LIMIT 32
  )
  UPDATE notebook_deletion_requests d
     SET state='deleting', current_step='claimed', attempts=d.attempts+1
    FROM candidates c
   WHERE d.request_id=c.request_id
     AND d.tenant_id=c.tenant_id
     AND d.workspace_id=c.workspace_id
  RETURNING c.tenant_id, c.workspace_id, c.actor_id, c.request_id;
END $$;
REVOKE ALL ON FUNCTION claim_notebook_deletion_startup() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION claim_notebook_deletion_startup() TO daon_app;
ALTER FUNCTION claim_notebook_deletion_startup() OWNER TO daon_app;
