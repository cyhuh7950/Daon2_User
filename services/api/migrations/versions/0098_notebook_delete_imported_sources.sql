-- 0098: 웹·법령을 가져온 기록이 있는 노트북도 지우고, 가져온 원문 파일까지 지운다.
-- 전에는 가져오기 요청·원문 기록의 FK가 소스와 노트북 삭제를 막았다. 실패한 가져오기 한 번만 있어도 막혔다.
-- 앱 역할에는 새 권한을 주지 않는다. 삭제 함수 소유자(daon_notebook_delete)만 지우는 노트북의 행을 보고 지운다.
CREATE POLICY notebook_cleanup_select ON public.website_import_requests FOR SELECT TO daon_notebook_delete USING (
  tenant_id=nullif(current_setting('app.tenant_id',true),'')
  AND workspace_id=nullif(current_setting('app.workspace_id',true),'')
  AND notebook_id=nullif(current_setting('app.notebook_cleanup_scope',true),'')
);
CREATE POLICY notebook_cleanup_delete ON public.website_import_requests FOR DELETE TO daon_notebook_delete USING (
  tenant_id=nullif(current_setting('app.tenant_id',true),'')
  AND workspace_id=nullif(current_setting('app.workspace_id',true),'')
  AND notebook_id=nullif(current_setting('app.notebook_cleanup_scope',true),'')
);
CREATE POLICY notebook_cleanup_select ON public.website_source_snapshots FOR SELECT TO daon_notebook_delete USING (
  tenant_id=nullif(current_setting('app.tenant_id',true),'')
  AND workspace_id=nullif(current_setting('app.workspace_id',true),'')
  AND notebook_id=nullif(current_setting('app.notebook_cleanup_scope',true),'')
);
CREATE POLICY notebook_cleanup_delete ON public.website_source_snapshots FOR DELETE TO daon_notebook_delete USING (
  tenant_id=nullif(current_setting('app.tenant_id',true),'')
  AND workspace_id=nullif(current_setting('app.workspace_id',true),'')
  AND notebook_id=nullif(current_setting('app.notebook_cleanup_scope',true),'')
);
CREATE POLICY notebook_cleanup_select ON public.open_law_import_requests FOR SELECT TO daon_notebook_delete USING (
  tenant_id=nullif(current_setting('app.tenant_id',true),'')
  AND workspace_id=nullif(current_setting('app.workspace_id',true),'')
  AND notebook_id=nullif(current_setting('app.notebook_cleanup_scope',true),'')
);
CREATE POLICY notebook_cleanup_delete ON public.open_law_import_requests FOR DELETE TO daon_notebook_delete USING (
  tenant_id=nullif(current_setting('app.tenant_id',true),'')
  AND workspace_id=nullif(current_setting('app.workspace_id',true),'')
  AND notebook_id=nullif(current_setting('app.notebook_cleanup_scope',true),'')
);
CREATE POLICY notebook_cleanup_select ON public.open_law_source_snapshots FOR SELECT TO daon_notebook_delete USING (
  tenant_id=nullif(current_setting('app.tenant_id',true),'')
  AND workspace_id=nullif(current_setting('app.workspace_id',true),'')
  AND notebook_id=nullif(current_setting('app.notebook_cleanup_scope',true),'')
);
CREATE POLICY notebook_cleanup_delete ON public.open_law_source_snapshots FOR DELETE TO daon_notebook_delete USING (
  tenant_id=nullif(current_setting('app.tenant_id',true),'')
  AND workspace_id=nullif(current_setting('app.workspace_id',true),'')
  AND notebook_id=nullif(current_setting('app.notebook_cleanup_scope',true),'')
);

CREATE OR REPLACE FUNCTION public.guard_source_cleanup_delete() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog,pg_temp AS $$
DECLARE v jsonb:=to_jsonb(OLD); k text;
BEGIN
  k:=coalesce(v->>'record_id',v->>'object_id',v->>'job_id',v->>'event_id',v->>'snapshot_id',v->>'source_id');
  IF TG_TABLE_NAME IN ('website_import_requests','open_law_import_requests') THEN k:=v->>'request_id'; END IF;
  IF TG_TABLE_NAME='notebook_bindings' THEN k:=v->>'record_id'; END IF;
  IF TG_TABLE_NAME='object_outbox_events' THEN k:=v->>'event_id'; END IF;
  IF current_user='daon_notebook_delete' AND EXISTS(
      SELECT 1 FROM public.source_cleanup_requests r
      WHERE r.tenant_id=v->>'tenant_id' AND r.workspace_id=v->>'workspace_id'
        AND r.request_id=nullif(current_setting('app.source_cleanup_request',true),'')
        AND NOT r.database_removed
        AND r.delete_rows->TG_TABLE_NAME @> jsonb_build_array(k)
        AND (TG_TABLE_NAME<>'notebook_bindings' OR (v->>'notebook_id'=r.notebook_id AND v->>'binding_kind'='source'))
  ) THEN RETURN OLD; END IF;
  -- 0098: 노트북 영구 삭제 함수가 지우는 그 노트북의 웹·법령 가져오기 기록만 추가로 허용한다.
  IF current_user='daon_notebook_delete'
    AND TG_TABLE_NAME IN ('website_import_requests','website_source_snapshots','open_law_import_requests','open_law_source_snapshots')
    AND v->>'tenant_id'=nullif(current_setting('app.tenant_id',true),'')
    AND v->>'workspace_id'=nullif(current_setting('app.workspace_id',true),'')
    AND v->>'notebook_id'=nullif(current_setting('app.notebook_cleanup_scope',true),'')
  THEN RETURN OLD; END IF;
  RAISE EXCEPTION 'SOURCE_CLEANUP_DELETE_DENIED' USING ERRCODE='42501';
END $$;

-- 0094의 규칙(공유 Source 남김, 보존 보류·공유 객체 막기, 판 사슬)은 그대로다.
-- CREATE OR REPLACE는 소유자와 EXECUTE 권한을 유지한다. superuser로 실행한다.
CREATE OR REPLACE FUNCTION public.delete_notebook_scope(p_tenant_id text, p_workspace_id text, p_notebook_id text)
RETURNS TABLE(source_id text, source_version_id text, object_id text, object_key text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path TO pg_catalog, public, pg_temp AS $$
DECLARE
  v_shared_source_ids text[];
  v_source_ids text[];
  v_bound_versions text[];
  v_source_versions text[];
  v_object_ids text[];
  v_import_objects text[];
BEGIN
  IF p_tenant_id IS NULL OR p_workspace_id IS NULL OR p_notebook_id IS NULL THEN
    RAISE EXCEPTION 'NOTEBOOK_SCOPE_INVALID' USING ERRCODE='22023';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM notebooks WHERE tenant_id=p_tenant_id AND workspace_id=p_workspace_id AND notebook_id=p_notebook_id) THEN
    RAISE EXCEPTION 'NOTEBOOK_NOT_FOUND' USING ERRCODE='P0002';
  END IF;
  -- 0092: 같은 Source를 연결한 노트북 삭제가 동시에 돌면 서로를 공유로 보고 둘 다 남길 수 있으므로,
  -- 이 노트북의 Source마다 거래 단위 잠금을 정해진 순서로 잡아 차례로 처리한다(뒤 거래는 앞 거래의 결과를 본다).
  PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended('notebook-source:'||p_tenant_id||':'||p_workspace_id||':'||r.record_id, 0))
     FROM (SELECT DISTINCT b.record_id FROM notebook_bindings b
            WHERE b.tenant_id=p_tenant_id AND b.workspace_id=p_workspace_id
              AND b.notebook_id=p_notebook_id AND b.binding_kind='source'
            ORDER BY b.record_id) r;
  -- 0092: 다른 노트북도 연결한 Source는 지우지 않고 이 노트북의 연결만 끊는다(마지막 노트북이 지울 때 실제 삭제).
  SELECT coalesce(array_agg(DISTINCT b.record_id), ARRAY[]::text[])
    INTO v_shared_source_ids
    FROM notebook_bindings b
   WHERE b.tenant_id=p_tenant_id AND b.workspace_id=p_workspace_id
     AND b.notebook_id=p_notebook_id AND b.binding_kind='source'
     AND EXISTS (
       SELECT 1 FROM notebook_bindings other
        WHERE other.tenant_id=b.tenant_id AND other.workspace_id=b.workspace_id
          AND other.binding_kind='source' AND other.record_id=b.record_id
          AND other.notebook_id<>b.notebook_id
     );
  IF EXISTS (
    SELECT 1 FROM legal_holds h JOIN notebook_bindings b ON b.tenant_id=h.tenant_id AND b.workspace_id=h.workspace_id AND b.record_id=h.source_id
    WHERE h.tenant_id=p_tenant_id AND h.workspace_id=p_workspace_id AND h.state='active' AND b.notebook_id=p_notebook_id AND b.binding_kind='source'
  ) THEN
    RAISE EXCEPTION 'RETENTION_HOLD' USING ERRCODE='55000';
  END IF;
  SELECT coalesce(array_agg(DISTINCT b.record_id), ARRAY[]::text[]),
         coalesce(array_agg(DISTINCT b.version_id) FILTER (WHERE b.version_id IS NOT NULL), ARRAY[]::text[])
    INTO v_source_ids, v_bound_versions
    FROM notebook_bindings b
   WHERE b.tenant_id=p_tenant_id AND b.workspace_id=p_workspace_id
     AND b.notebook_id=p_notebook_id AND b.binding_kind='source'
   AND b.record_id<>ALL(v_shared_source_ids);
  -- 0094: 지우는 Source의 판은 노트북에 연결되지 않은 새 판까지 모두 지운다(앞 판만 지우려다 판 사슬에 막히지 않게).
  SELECT coalesce(array_agg(DISTINCT x.version_id), ARRAY[]::text[])
    INTO v_source_versions
    FROM (SELECT unnest(v_bound_versions) AS version_id
          UNION SELECT sv.record_id FROM source_versions sv
           WHERE sv.tenant_id=p_tenant_id AND sv.workspace_id=p_workspace_id
             AND sv.source_id=ANY(v_source_ids)) x;
  -- 지울 판과 같은 저장 객체를 지우지 않는 다른 판이 쓰면 계속 막는다.
  IF EXISTS (
    SELECT 1
    FROM source_versions other
    WHERE other.tenant_id=p_tenant_id AND other.workspace_id=p_workspace_id
      AND other.object_id IS NOT NULL
      AND other.record_id<>ALL(v_source_versions)
      AND other.object_id IN (
        SELECT selected.object_id FROM source_versions selected
        WHERE selected.tenant_id=p_tenant_id AND selected.workspace_id=p_workspace_id
          AND selected.record_id=ANY(v_source_versions)
          AND selected.object_id IS NOT NULL
      )
    ) THEN
      RAISE EXCEPTION 'DELETE_SHARED_DATA_BLOCKED' USING ERRCODE='55000';
  END IF;
  SELECT coalesce(array_agg(DISTINCT sv.object_id) FILTER (WHERE sv.object_id IS NOT NULL), ARRAY[]::text[])
    INTO v_object_ids
    FROM source_versions sv
   WHERE sv.tenant_id=p_tenant_id AND sv.workspace_id=p_workspace_id
     AND sv.record_id=ANY(v_source_versions);
  -- 0098: 웹·법령을 가져오며 만든 원문·글 파일도 지운다. 실패하거나 다시 시도한 요청의 파일은 요청 기록에만 남아 있다.
  -- 남기는 공유 Source가 쓰는 글 파일은 뺀다. 이 값은 아래 좁은 RLS·삭제 허용 규칙이 읽으며 끝날 때 비운다.
  PERFORM pg_catalog.set_config('app.notebook_cleanup_scope', p_notebook_id, true);
  SELECT coalesce(array_agg(DISTINCT x.object_id), ARRAY[]::text[])
    INTO v_import_objects
    FROM (SELECT unnest(ARRAY[r.raw_object_id,r.text_object_id]) AS object_id FROM website_import_requests r
           WHERE r.tenant_id=p_tenant_id AND r.workspace_id=p_workspace_id AND r.notebook_id=p_notebook_id
          UNION SELECT unnest(ARRAY[r.raw_object_id,r.text_object_id]) FROM open_law_import_requests r
           WHERE r.tenant_id=p_tenant_id AND r.workspace_id=p_workspace_id AND r.notebook_id=p_notebook_id
          UNION SELECT unnest(ARRAY[h.item->>'raw_object_id',h.item->>'text_object_id'])
            FROM website_import_requests r CROSS JOIN LATERAL jsonb_array_elements(r.history) AS h(item)
           WHERE r.tenant_id=p_tenant_id AND r.workspace_id=p_workspace_id AND r.notebook_id=p_notebook_id
          UNION SELECT unnest(ARRAY[h.item->>'raw_object_id',h.item->>'text_object_id'])
            FROM open_law_import_requests r CROSS JOIN LATERAL jsonb_array_elements(r.history) AS h(item)
           WHERE r.tenant_id=p_tenant_id AND r.workspace_id=p_workspace_id AND r.notebook_id=p_notebook_id) x
   WHERE x.object_id IS NOT NULL AND x.object_id<>ALL(v_object_ids)
     AND NOT EXISTS (SELECT 1 FROM source_versions kept WHERE kept.tenant_id=p_tenant_id
       AND kept.workspace_id=p_workspace_id AND kept.object_id=x.object_id);
  RETURN QUERY SELECT b.record_id, b.version_id, sv.object_id, o.object_key
    FROM notebook_bindings b LEFT JOIN source_versions sv ON sv.tenant_id=b.tenant_id AND sv.workspace_id=b.workspace_id AND sv.record_id=b.version_id
    LEFT JOIN object_records o ON o.tenant_id=sv.tenant_id AND o.workspace_id=sv.workspace_id AND o.object_id=sv.object_id
    WHERE b.tenant_id=p_tenant_id AND b.workspace_id=p_workspace_id AND b.notebook_id=p_notebook_id AND b.binding_kind='source'
      AND b.record_id<>ALL(v_shared_source_ids)
    UNION ALL
    SELECT sv.source_id, sv.record_id, sv.object_id, o.object_key
    FROM source_versions sv
    LEFT JOIN object_records o ON o.tenant_id=sv.tenant_id AND o.workspace_id=sv.workspace_id AND o.object_id=sv.object_id
    WHERE sv.tenant_id=p_tenant_id AND sv.workspace_id=p_workspace_id
      AND sv.record_id=ANY(v_source_versions) AND sv.record_id<>ALL(v_bound_versions)
    UNION ALL
    SELECT NULL::text, NULL::text, o.object_id, o.object_key
    FROM object_records o
    WHERE o.tenant_id=p_tenant_id AND o.workspace_id=p_workspace_id AND o.object_id=ANY(v_import_objects);
  v_object_ids := v_object_ids||v_import_objects;
  -- 0098: 가져오기 요청과 원문 기록은 서로를 가리키므로 한 문장에서 함께 지운다. 소스·노트북보다 먼저 지워야 FK에 막히지 않는다.
  WITH snapshots AS (
    DELETE FROM website_source_snapshots d
     WHERE d.tenant_id=p_tenant_id AND d.workspace_id=p_workspace_id AND d.notebook_id=p_notebook_id)
  DELETE FROM website_import_requests d
   WHERE d.tenant_id=p_tenant_id AND d.workspace_id=p_workspace_id AND d.notebook_id=p_notebook_id;
  WITH snapshots AS (
    DELETE FROM open_law_source_snapshots d
     WHERE d.tenant_id=p_tenant_id AND d.workspace_id=p_workspace_id AND d.notebook_id=p_notebook_id)
  DELETE FROM open_law_import_requests d
   WHERE d.tenant_id=p_tenant_id AND d.workspace_id=p_workspace_id AND d.notebook_id=p_notebook_id;
  PERFORM pg_catalog.set_config('app.notebook_cleanup_scope', '', true);
  ALTER TABLE sources DISABLE TRIGGER USER;
  ALTER TABLE source_versions DISABLE TRIGGER USER;
  ALTER TABLE object_records DISABLE TRIGGER USER;
  ALTER TABLE document_processing_job_attempts DISABLE TRIGGER USER;
  ALTER TABLE document_processing_jobs DISABLE TRIGGER USER;
  ALTER TABLE processing_runs DISABLE TRIGGER USER;
  ALTER TABLE knowledge_registrations DISABLE TRIGGER USER;
  ALTER TABLE evidence_references DISABLE TRIGGER USER;
  ALTER TABLE citations DISABLE TRIGGER USER;
  ALTER TABLE evidence_spans DISABLE TRIGGER USER;
  ALTER TABLE transcript_segments DISABLE TRIGGER USER;
  ALTER TABLE transcript_versions DISABLE TRIGGER USER;
  ALTER TABLE transcription_runs DISABLE TRIGGER USER;
  ALTER TABLE extraction_evidence DISABLE TRIGGER USER;
  ALTER TABLE understanding_results DISABLE TRIGGER USER;
  ALTER TABLE index_versions DISABLE TRIGGER USER;
  ALTER TABLE sync_reindex_requests DISABLE TRIGGER USER;
  ALTER TABLE sync_target_versions DISABLE TRIGGER USER;
  ALTER TABLE durable_jobs DISABLE TRIGGER USER;
  ALTER TABLE object_outbox_events DISABLE TRIGGER USER;
  ALTER TABLE job_attempts DISABLE TRIGGER USER;
  DELETE FROM document_processing_job_attempts d
   WHERE d.tenant_id=p_tenant_id AND d.workspace_id=p_workspace_id
     AND d.job_id IN (
       SELECT j.job_id FROM document_processing_jobs j
        WHERE j.tenant_id=p_tenant_id AND j.workspace_id=p_workspace_id
          AND j.source_version_id=ANY(v_source_versions)
     );
  DELETE FROM document_processing_jobs d WHERE d.tenant_id=p_tenant_id AND d.workspace_id=p_workspace_id AND d.source_version_id=ANY(v_source_versions);
  DELETE FROM knowledge_registrations d WHERE d.tenant_id=p_tenant_id AND d.workspace_id=p_workspace_id AND d.registered_source_version_id=ANY(v_source_versions);
  DELETE FROM evidence_references d WHERE d.tenant_id=p_tenant_id AND d.workspace_id=p_workspace_id AND d.source_version_id=ANY(v_source_versions);
  DELETE FROM citations d WHERE d.tenant_id=p_tenant_id AND d.workspace_id=p_workspace_id AND d.source_version_id=ANY(v_source_versions);
  DELETE FROM evidence_spans d WHERE d.tenant_id=p_tenant_id AND d.workspace_id=p_workspace_id AND d.source_version_id=ANY(v_source_versions);
  DELETE FROM transcript_segments d WHERE d.tenant_id=p_tenant_id AND d.workspace_id=p_workspace_id AND d.transcript_version_id IN (SELECT t.record_id FROM transcript_versions t WHERE t.tenant_id=p_tenant_id AND t.workspace_id=p_workspace_id AND t.source_version_id=ANY(v_source_versions));
  DELETE FROM transcript_versions d WHERE d.tenant_id=p_tenant_id AND d.workspace_id=p_workspace_id AND d.source_version_id=ANY(v_source_versions);
  DELETE FROM transcription_runs d WHERE d.tenant_id=p_tenant_id AND d.workspace_id=p_workspace_id AND d.source_version_id=ANY(v_source_versions);
  DELETE FROM extraction_evidence d WHERE d.tenant_id=p_tenant_id AND d.workspace_id=p_workspace_id AND d.source_version_id=ANY(v_source_versions);
  DELETE FROM understanding_results d WHERE d.tenant_id=p_tenant_id AND d.workspace_id=p_workspace_id AND d.source_version_id=ANY(v_source_versions);
  DELETE FROM processing_runs d WHERE d.tenant_id=p_tenant_id AND d.workspace_id=p_workspace_id AND d.source_version_id=ANY(v_source_versions);
  DELETE FROM index_versions d WHERE d.tenant_id=p_tenant_id AND d.workspace_id=p_workspace_id AND d.source_version_id=ANY(v_source_versions);
  -- 0094: 지울 동기화 판을 가리키는 재색인 요청이 남으면 FK가 삭제를 막으므로 먼저 지운다.
  DELETE FROM sync_reindex_requests d
   WHERE d.tenant_id=p_tenant_id AND d.workspace_id=p_workspace_id
     AND d.target_version_id IN (SELECT t.target_version_id FROM sync_target_versions t
                                  WHERE t.tenant_id=p_tenant_id AND t.workspace_id=p_workspace_id AND t.object_id=ANY(v_object_ids));
  DELETE FROM sync_target_versions d WHERE d.tenant_id=p_tenant_id AND d.workspace_id=p_workspace_id AND d.object_id=ANY(v_object_ids);
  WHILE EXISTS (SELECT 1 FROM source_versions WHERE tenant_id=p_tenant_id AND workspace_id=p_workspace_id AND record_id=ANY(v_source_versions)) LOOP
    DELETE FROM source_versions sv
     WHERE sv.tenant_id=p_tenant_id AND sv.workspace_id=p_workspace_id AND sv.record_id=ANY(v_source_versions)
       AND NOT EXISTS (SELECT 1 FROM source_versions child WHERE child.tenant_id=sv.tenant_id AND child.workspace_id=sv.workspace_id AND child.previous_version_id=sv.record_id);
    IF NOT FOUND THEN
      RAISE EXCEPTION 'SOURCE_VERSION_DEPENDENCY_BLOCKED' USING ERRCODE='55000';
    END IF;
  END LOOP;
  DELETE FROM sources d WHERE d.tenant_id=p_tenant_id AND d.workspace_id=p_workspace_id AND d.record_id=ANY(v_source_ids)
    AND NOT EXISTS (SELECT 1 FROM source_versions sv WHERE sv.tenant_id=p_tenant_id AND sv.workspace_id=p_workspace_id AND sv.source_id=d.record_id);
  DELETE FROM job_attempts d
   WHERE d.tenant_id=p_tenant_id AND d.workspace_id=p_workspace_id
     AND d.job_id IN (SELECT j.job_id FROM durable_jobs j JOIN object_outbox_events e
                        ON e.tenant_id=j.tenant_id AND e.workspace_id=j.workspace_id AND e.event_id=j.event_id
                       WHERE j.tenant_id=p_tenant_id AND j.workspace_id=p_workspace_id AND e.object_id=ANY(v_object_ids));
  DELETE FROM durable_jobs d WHERE d.tenant_id=p_tenant_id AND d.workspace_id=p_workspace_id AND d.event_id IN
    (SELECT e.event_id FROM object_outbox_events e WHERE e.tenant_id=p_tenant_id AND e.workspace_id=p_workspace_id AND e.object_id=ANY(v_object_ids));
  DELETE FROM object_outbox_events d WHERE d.tenant_id=p_tenant_id AND d.workspace_id=p_workspace_id AND d.object_id=ANY(v_object_ids);
  DELETE FROM object_records d WHERE d.tenant_id=p_tenant_id AND d.workspace_id=p_workspace_id AND d.object_id=ANY(v_object_ids)
    AND NOT EXISTS (SELECT 1 FROM source_versions sv WHERE sv.tenant_id=p_tenant_id AND sv.workspace_id=p_workspace_id AND sv.object_id=d.object_id)
    AND NOT EXISTS (SELECT 1 FROM index_versions iv WHERE iv.tenant_id=p_tenant_id AND iv.workspace_id=p_workspace_id AND iv.object_id=d.object_id);
  ALTER TABLE notebook_source_unbindings DISABLE TRIGGER USER;
  ALTER TABLE notebook_source_unbinding_idempotency DISABLE TRIGGER USER;
  ALTER TABLE notebook_idempotency DISABLE TRIGGER USER;
  ALTER TABLE notebook_activities DISABLE TRIGGER USER;
  ALTER TABLE notebook_bindings DISABLE TRIGGER USER;
  ALTER TABLE notebook_metadata_versions DISABLE TRIGGER USER;
  ALTER TABLE notebooks DISABLE TRIGGER USER;
  DELETE FROM notebook_source_unbinding_idempotency WHERE tenant_id=p_tenant_id AND workspace_id=p_workspace_id AND notebook_id=p_notebook_id;
  DELETE FROM notebook_source_unbindings WHERE tenant_id=p_tenant_id AND workspace_id=p_workspace_id AND notebook_id=p_notebook_id;
  DELETE FROM notebook_idempotency WHERE tenant_id=p_tenant_id AND workspace_id=p_workspace_id AND notebook_id=p_notebook_id;
  DELETE FROM notebook_activities WHERE tenant_id=p_tenant_id AND workspace_id=p_workspace_id AND notebook_id=p_notebook_id;
  DELETE FROM notebook_bindings WHERE tenant_id=p_tenant_id AND workspace_id=p_workspace_id AND notebook_id=p_notebook_id;
  DELETE FROM notebook_metadata_versions WHERE tenant_id=p_tenant_id AND workspace_id=p_workspace_id AND notebook_id=p_notebook_id;
  DELETE FROM notebooks WHERE tenant_id=p_tenant_id AND workspace_id=p_workspace_id AND notebook_id=p_notebook_id;
  ALTER TABLE notebook_source_unbindings ENABLE TRIGGER USER;
  ALTER TABLE notebook_source_unbinding_idempotency ENABLE TRIGGER USER;
  ALTER TABLE notebook_idempotency ENABLE TRIGGER USER;
  ALTER TABLE notebook_activities ENABLE TRIGGER USER;
  ALTER TABLE notebook_bindings ENABLE TRIGGER USER;
  ALTER TABLE notebook_metadata_versions ENABLE TRIGGER USER;
  ALTER TABLE notebooks ENABLE TRIGGER USER;
  ALTER TABLE sources ENABLE TRIGGER USER;
  ALTER TABLE source_versions ENABLE TRIGGER USER;
  ALTER TABLE object_records ENABLE TRIGGER USER;
  ALTER TABLE document_processing_job_attempts ENABLE TRIGGER USER;
  ALTER TABLE document_processing_jobs ENABLE TRIGGER USER;
  ALTER TABLE processing_runs ENABLE TRIGGER USER;
  ALTER TABLE knowledge_registrations ENABLE TRIGGER USER;
  ALTER TABLE evidence_references ENABLE TRIGGER USER;
  ALTER TABLE citations ENABLE TRIGGER USER;
  ALTER TABLE evidence_spans ENABLE TRIGGER USER;
  ALTER TABLE transcript_segments ENABLE TRIGGER USER;
  ALTER TABLE transcript_versions ENABLE TRIGGER USER;
  ALTER TABLE transcription_runs ENABLE TRIGGER USER;
  ALTER TABLE extraction_evidence ENABLE TRIGGER USER;
  ALTER TABLE understanding_results ENABLE TRIGGER USER;
  ALTER TABLE index_versions ENABLE TRIGGER USER;
  ALTER TABLE sync_reindex_requests ENABLE TRIGGER USER;
  ALTER TABLE sync_target_versions ENABLE TRIGGER USER;
  ALTER TABLE durable_jobs ENABLE TRIGGER USER;
  ALTER TABLE object_outbox_events ENABLE TRIGGER USER;
  ALTER TABLE job_attempts ENABLE TRIGGER USER;
END $$;
