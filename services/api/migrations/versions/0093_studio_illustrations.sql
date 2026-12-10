-- 0093: 스튜디오 삽화(디자인 3단계).
-- 1) 능력 보정: 능력 없이 저장됐거나(글 생성 확인 실패) 글 생성으로만 잘못 표시된 그림 모델(Gemini 이미지·Imagen)에
--    image_generation을 준다. 행이 바뀌므로 catalog_version을 올린다. 이름 규칙은 provider_catalog.image_capabilities와 같다(앞의 models/ 무시).
--    사람이 고친 행(override_applied)과 다른 능력을 가진 행은 건드리지 않는다.
UPDATE system_provider_models
   SET reported_capabilities = ARRAY['image_generation']::text[],
       effective_capabilities = ARRAY['image_generation']::text[],
       catalog_version = catalog_version + 1,
       updated_at = now()
 WHERE (cardinality(effective_capabilities) = 0
        OR effective_capabilities = ARRAY['text_generation']::text[])
   AND NOT override_applied
   AND (lower(regexp_replace(model_id, '^models/', '')) LIKE 'gemini-%-image%'
        OR lower(regexp_replace(model_id, '^models/', '')) LIKE '%-image-preview'
        OR lower(regexp_replace(model_id, '^models/', '')) LIKE 'imagen-%');

-- 2) 사용자 그림 설정: 사용자별 한 줄. 행이 없으면 서비스가 기본값(skip·검사 켬·10장)을 쓴다. 본인 행만 보고 쓴다(행 수준 보안).
CREATE TABLE user_studio_image_preferences (
  tenant_id text NOT NULL,
  actor_id text NOT NULL,
  on_failure text NOT NULL DEFAULT 'skip' CHECK (on_failure IN ('skip','stop')),
  inspect boolean NOT NULL DEFAULT true,
  max_images int NOT NULL DEFAULT 10 CHECK (max_images BETWEEN 1 AND 200),
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, actor_id)
);
ALTER TABLE user_studio_image_preferences ENABLE ROW LEVEL SECURITY;
ALTER TABLE user_studio_image_preferences FORCE ROW LEVEL SECURITY;
CREATE POLICY user_studio_image_preferences_scope ON user_studio_image_preferences
  USING (tenant_id = nullif(current_setting('app.tenant_id', true), '')
         AND actor_id = nullif(current_setting('app.actor_id', true), ''))
  WITH CHECK (tenant_id = nullif(current_setting('app.tenant_id', true), '')
              AND actor_id = nullif(current_setting('app.actor_id', true), ''));
GRANT SELECT, INSERT, UPDATE ON user_studio_image_preferences TO daon_app;

-- 3) 조직 그림 상한(조직 최대): 조직당 한 줄. 같은 조직 안에서만 읽고 쓴다. 쓰기는 서비스가 관리자만 허용한다.
CREATE TABLE studio_image_policy (
  tenant_id text PRIMARY KEY,
  max_images int NOT NULL DEFAULT 20 CHECK (max_images BETWEEN 1 AND 200),
  updated_at timestamptz NOT NULL DEFAULT now(),
  updated_by text
);
ALTER TABLE studio_image_policy ENABLE ROW LEVEL SECURITY;
ALTER TABLE studio_image_policy FORCE ROW LEVEL SECURITY;
CREATE POLICY studio_image_policy_scope ON studio_image_policy
  USING (tenant_id = nullif(current_setting('app.tenant_id', true), ''))
  WITH CHECK (tenant_id = nullif(current_setting('app.tenant_id', true), ''));
GRANT SELECT, INSERT, UPDATE ON studio_image_policy TO daon_app;
