-- 0093 되돌리기: 0093이 준 image_generation 능력만 비운다(사람이 고친 행은 그대로 둔다).
UPDATE system_provider_models
   SET reported_capabilities = '{}'::text[],
       effective_capabilities = '{}'::text[],
       updated_at = now()
 WHERE effective_capabilities = ARRAY['image_generation']::text[]
   AND reported_capabilities = ARRAY['image_generation']::text[]
   AND NOT override_applied
   AND (lower(regexp_replace(model_id, '^models/', '')) LIKE 'gemini-%-image%'
        OR lower(regexp_replace(model_id, '^models/', '')) LIKE '%-image-preview'
        OR lower(regexp_replace(model_id, '^models/', '')) LIKE 'imagen-%');
