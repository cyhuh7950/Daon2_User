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
