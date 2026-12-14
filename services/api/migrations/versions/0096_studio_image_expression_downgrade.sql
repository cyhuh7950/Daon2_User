-- 0096 되돌리기: 더한 열을 거꾸로 지운다. 사용자가 고른 표현 방식·그림 모델은 사라지고 기본형으로 돌아간다.
ALTER TABLE user_studio_image_preferences DROP CONSTRAINT user_studio_image_preferences_image_model_pair;
ALTER TABLE user_studio_image_preferences DROP COLUMN image_model_id;
ALTER TABLE user_studio_image_preferences DROP COLUMN image_connection_id;
ALTER TABLE user_studio_image_preferences DROP COLUMN expression;
