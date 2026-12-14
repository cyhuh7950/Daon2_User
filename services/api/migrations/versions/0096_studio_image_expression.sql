-- 0096: 사용자 그림 설정에 표현 방식과 그림 모델을 더한다.
-- expression: basic(기본형, 기본) | editable(기본형 + 그림). 행이 없거나 기존 행이면 basic이다.
-- image_connection_id·image_model_id: 사용자가 고른 그림 모델. 둘 다 비었거나 둘 다 차 있어야 한다.
-- 글을 쓰는 모델은 작업 공간 기본값 그대로이며 여기서 고르지 않는다. 기존 행 수준 보안·권한을 그대로 쓴다.
ALTER TABLE user_studio_image_preferences
  ADD COLUMN expression text NOT NULL DEFAULT 'basic' CHECK (expression IN ('basic','editable')),
  ADD COLUMN image_connection_id text,
  ADD COLUMN image_model_id text,
  ADD CONSTRAINT user_studio_image_preferences_image_model_pair
    CHECK ((image_connection_id IS NULL) = (image_model_id IS NULL));
