-- 0093: 스튜디오 삽화(디자인 3단계).
-- 1) 능력 보정: 목록에는 있으나 글 생성 확인에 실패해 능력 없이 저장된 그림 모델(Gemini 이미지·Imagen)에
--    image_generation을 준다. 이름 규칙은 provider_catalog.image_capabilities와 같다(앞의 models/ 무시).
--    사람이 고친 행(override_applied)과 능력이 이미 있는 행은 건드리지 않는다.
UPDATE system_provider_models
   SET reported_capabilities = ARRAY['image_generation']::text[],
       effective_capabilities = ARRAY['image_generation']::text[],
       updated_at = now()
 WHERE cardinality(effective_capabilities) = 0
   AND NOT override_applied
   AND (lower(regexp_replace(model_id, '^models/', '')) LIKE 'gemini-%-image%'
        OR lower(regexp_replace(model_id, '^models/', '')) LIKE '%-image-preview'
        OR lower(regexp_replace(model_id, '^models/', '')) LIKE 'imagen-%');
