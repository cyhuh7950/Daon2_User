-- 관리자 화면 「답변 비교」(WO-N18). 새 표 네 개만 더하고 기존 표·함수·정책은 바꾸지 않는다.
-- 표의 주인은 이관을 실행한 superuser다. daon_app에는 아래에 적은 권한만 준다(판정은 더하기만 하고, 지우는 것은 외래키가 한다).
-- 작업자는 조직을 모른 채 시작하므로 전용 capability에만 실행·결과를 연다. 정답이 든 사례 세트와 판정은 작업자에게 보이지 않는다.
DO $precondition$
BEGIN
  IF NOT (SELECT rolsuper FROM pg_catalog.pg_roles WHERE rolname=current_user)
    OR (SELECT count(*) FROM public.alembic_version)<>1
    OR (SELECT version_num FROM public.alembic_version)<>'0099'
    OR NOT EXISTS(SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='daon_app' AND NOT rolsuper AND NOT rolbypassrls) THEN
    RAISE EXCEPTION 'ANSWER_COMPARISON_PRECONDITION' USING ERRCODE='55000';
  END IF;
END $precondition$;

CREATE TABLE public.answer_comparison_sets (
  tenant_id text NOT NULL,
  workspace_id text NOT NULL,
  set_id text NOT NULL CHECK (set_id ~ '^acs-[0-9a-f]{32}$'),
  version integer NOT NULL CHECK (version>0),
  name text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 80),
  package jsonb NOT NULL CHECK (jsonb_typeof(package)='object' AND octet_length(package::text)<=4096),
  cases jsonb NOT NULL CHECK (jsonb_typeof(cases)='array' AND jsonb_array_length(cases) BETWEEN 1 AND 200 AND octet_length(cases::text)<=2097152),
  created_by text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  deleted_at timestamptz,
  PRIMARY KEY (tenant_id,workspace_id,set_id,version)
);

CREATE TABLE public.answer_comparison_runs (
  tenant_id text NOT NULL,
  workspace_id text NOT NULL,
  run_id text NOT NULL CHECK (run_id ~ '^acr-[0-9a-f]{32}$'),
  set_id text NOT NULL,
  set_version integer NOT NULL,
  cases jsonb NOT NULL CHECK (jsonb_typeof(cases)='array' AND jsonb_array_length(cases) BETWEEN 1 AND 200 AND octet_length(cases::text)<=2097152),
  package jsonb NOT NULL CHECK (jsonb_typeof(package)='object'),
  model jsonb NOT NULL CHECK (jsonb_typeof(model)='object' AND octet_length(model::text)<=4096),
  rounds integer NOT NULL CHECK (rounds BETWEEN 1 AND 3),
  state text NOT NULL DEFAULT 'queued' CHECK (state IN ('queued','running','stopping','stopped','failed','done')),
  reason text CHECK (reason IS NULL OR reason ~ '^[A-Z][A-Z0-9_]{2,63}$'),
  calls integer NOT NULL DEFAULT 0 CHECK (calls>=0),
  call_limit integer NOT NULL CHECK (call_limit BETWEEN 1 AND 5000),
  worker_id text,
  lease_token text,
  lease_until timestamptz,
  stalls integer NOT NULL DEFAULT 0 CHECK (stalls>=0),
  opened jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(opened)='array'),
  created_by text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  started_at timestamptz,
  finished_at timestamptz,
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id,workspace_id,run_id),
  FOREIGN KEY (tenant_id,workspace_id,set_id,set_version) REFERENCES public.answer_comparison_sets(tenant_id,workspace_id,set_id,version),
  CHECK (state NOT IN ('running','stopping') OR (lease_token IS NOT NULL AND lease_until IS NOT NULL))
);
-- 시스템 전체에서 한 번에 하나만 돈다.
CREATE UNIQUE INDEX answer_comparison_runs_one_active ON public.answer_comparison_runs((true)) WHERE state IN ('queued','running','stopping');

CREATE TABLE public.answer_comparison_results (
  tenant_id text NOT NULL,
  workspace_id text NOT NULL,
  run_id text NOT NULL,
  case_id text NOT NULL CHECK (case_id ~ '^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$'),
  round integer NOT NULL CHECK (round BETWEEN 1 AND 3),
  status text NOT NULL CHECK (status IN ('comparable','not_comparable','unmeasured')),
  reasons jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(reasons)='array'),
  documents_arm jsonb NOT NULL CHECK (jsonb_typeof(documents_arm)='object'),
  ontology_arm jsonb NOT NULL CHECK (jsonb_typeof(ontology_arm)='object'),
  first_arm text NOT NULL CHECK (first_arm IN ('documents','ontology')),
  side_a text NOT NULL CHECK (side_a IN ('documents','ontology')),
  guessable boolean NOT NULL,
  edition text CHECK (edition IS NULL OR edition ~ '^[0-9a-f]{64}$'),
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id,workspace_id,run_id,case_id,round),
  FOREIGN KEY (tenant_id,workspace_id,run_id) REFERENCES public.answer_comparison_runs(tenant_id,workspace_id,run_id) ON DELETE CASCADE,
  CHECK (octet_length(documents_arm::text)+octet_length(ontology_arm::text)<=1048576)
);

CREATE TABLE public.answer_comparison_marks (
  tenant_id text NOT NULL,
  workspace_id text NOT NULL,
  mark_id text NOT NULL CHECK (mark_id ~ '^acm-[0-9a-f]{32}$'),
  run_id text NOT NULL,
  case_id text NOT NULL,
  round integer NOT NULL,
  marks jsonb NOT NULL CHECK (jsonb_typeof(marks)='object' AND octet_length(marks::text)<=1024),
  note text NOT NULL DEFAULT '' CHECK (char_length(note)<=2000),
  unblinded boolean NOT NULL,
  marked_by text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  PRIMARY KEY (tenant_id,workspace_id,mark_id),
  FOREIGN KEY (tenant_id,workspace_id,run_id,case_id,round) REFERENCES public.answer_comparison_results(tenant_id,workspace_id,run_id,case_id,round) ON DELETE CASCADE
);
CREATE INDEX answer_comparison_marks_pair ON public.answer_comparison_marks(tenant_id,workspace_id,run_id,case_id,round,created_at);

DO $protect$
DECLARE name text;
BEGIN
  FOREACH name IN ARRAY ARRAY['answer_comparison_sets','answer_comparison_runs','answer_comparison_results','answer_comparison_marks'] LOOP
    EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY', name);
    EXECUTE format('ALTER TABLE public.%I FORCE ROW LEVEL SECURITY', name);
    EXECUTE format('REVOKE ALL ON TABLE public.%I FROM PUBLIC', name);
    EXECUTE format($policy$CREATE POLICY %I ON public.%I
      USING (tenant_id=nullif(current_setting('app.tenant_id',true),'') AND workspace_id=nullif(current_setting('app.workspace_id',true),'') AND current_setting('app.capability',true)='answer_comparison.admin')
      WITH CHECK (tenant_id=nullif(current_setting('app.tenant_id',true),'') AND workspace_id=nullif(current_setting('app.workspace_id',true),'') AND current_setting('app.capability',true)='answer_comparison.admin')$policy$, name||'_admin', name);
  END LOOP;
END $protect$;
CREATE POLICY answer_comparison_runs_worker_read ON public.answer_comparison_runs FOR SELECT USING (current_setting('app.capability',true)='answer_comparison.worker');
CREATE POLICY answer_comparison_runs_worker_write ON public.answer_comparison_runs FOR UPDATE
  USING (current_setting('app.capability',true)='answer_comparison.worker') WITH CHECK (current_setting('app.capability',true)='answer_comparison.worker');
CREATE POLICY answer_comparison_results_worker_read ON public.answer_comparison_results FOR SELECT USING (current_setting('app.capability',true)='answer_comparison.worker');
CREATE POLICY answer_comparison_results_worker_write ON public.answer_comparison_results FOR INSERT WITH CHECK (current_setting('app.capability',true)='answer_comparison.worker');
GRANT SELECT,INSERT ON public.answer_comparison_sets TO daon_app;
GRANT UPDATE (deleted_at) ON public.answer_comparison_sets TO daon_app;
GRANT SELECT,INSERT,UPDATE,DELETE ON public.answer_comparison_runs TO daon_app;
GRANT SELECT,INSERT,DELETE ON public.answer_comparison_results TO daon_app;
GRANT SELECT,INSERT ON public.answer_comparison_marks TO daon_app;
