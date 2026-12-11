-- 0095: 사용자 「자료 작성」 설정. 근거가 없을 때 표시하고 계속 쓸지(continue, 기본) 그 자리에서 멈출지(stop) 정한다.
-- 행이 없으면 기본값(continue)을 쓴다. 사용자 본인 행만 읽고 쓴다(행 수준 보안).
CREATE TABLE user_authoring_preferences (
  tenant_id text NOT NULL,
  actor_id text NOT NULL,
  on_missing_evidence text NOT NULL DEFAULT 'continue' CHECK (on_missing_evidence IN ('continue','stop')),
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, actor_id)
);
ALTER TABLE user_authoring_preferences ENABLE ROW LEVEL SECURITY;
ALTER TABLE user_authoring_preferences FORCE ROW LEVEL SECURITY;
CREATE POLICY user_authoring_preferences_scope ON user_authoring_preferences
  USING (tenant_id = nullif(current_setting('app.tenant_id', true), '')
         AND actor_id = nullif(current_setting('app.actor_id', true), ''))
  WITH CHECK (tenant_id = nullif(current_setting('app.tenant_id', true), '')
              AND actor_id = nullif(current_setting('app.actor_id', true), ''));
GRANT SELECT, INSERT, UPDATE ON user_authoring_preferences TO daon_app;
