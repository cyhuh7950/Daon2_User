-- 0093 되돌리기: 새로 만든 표(조직 그림 상한·사용자 그림 설정)를 거꾸로 지운다.
DROP TABLE studio_image_policy;
DROP TABLE user_studio_image_preferences;

-- 0093 되돌리기: 0093이 준 image_generation 능력만 비운다(사람이 고친 행은 그대로 둔다).
-- 원래 값이 「없음」이었는지 「text_generation」이었는지는 알 수 없으므로 비어 있는 상태로만 되돌린다.
UPDATE system_provider_models
   SET reported_capabilities = '{}'::text[],
       effective_capabilities = '{}'::text[],
       catalog_version = catalog_version + 1,
       updated_at = now()
 WHERE effective_capabilities = ARRAY['image_generation']::text[]
   AND reported_capabilities = ARRAY['image_generation']::text[]
   AND NOT override_applied
   AND (lower(regexp_replace(model_id, '^models/', '')) LIKE 'gemini-%-image%'
        OR lower(regexp_replace(model_id, '^models/', '')) LIKE '%-image-preview'
        OR lower(regexp_replace(model_id, '^models/', '')) LIKE 'imagen-%');
