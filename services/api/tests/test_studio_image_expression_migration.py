"""0096: 사용자 그림 설정에 표현 방식(기본형/기본형+그림)과 그림 모델 열을 더한다."""
from pathlib import Path

VERSIONS = Path(__file__).parents[1] / "migrations" / "versions"
UP = (VERSIONS / "0096_studio_image_expression.sql").read_text(encoding="utf-8")
DOWN = (VERSIONS / "0096_studio_image_expression_downgrade.sql").read_text(encoding="utf-8")


def test_0096_chains_after_0095():
    migration = (VERSIONS / "0096_studio_image_expression.py").read_text(encoding="utf-8")
    assert "revision = '0096'" in migration and "down_revision = '0095'" in migration
    assert "0096_studio_image_expression_downgrade.sql" in migration


def test_0096_adds_expression_and_model_columns_with_checks():
    assert UP.count("ALTER TABLE user_studio_image_preferences") == 1
    assert "ADD COLUMN expression text NOT NULL DEFAULT 'basic' CHECK (expression IN ('basic','editable'))" in UP
    assert "ADD COLUMN image_connection_id text" in UP and "ADD COLUMN image_model_id text" in UP
    assert "CHECK ((image_connection_id IS NULL) = (image_model_id IS NULL))" in UP
    assert "user_studio_image_preferences_image_model_pair" in UP
    # 새 표·정책을 만들지 않는다: 기존 행 수준 보안·권한을 그대로 쓴다.
    assert "CREATE TABLE" not in UP and "GRANT" not in UP


def test_0096_downgrade_drops_what_up_added_in_reverse_order():
    assert DOWN.index("DROP CONSTRAINT user_studio_image_preferences_image_model_pair") < DOWN.index("DROP COLUMN image_model_id")
    for column in ("image_model_id", "image_connection_id", "expression"):
        assert f"DROP COLUMN {column}" in DOWN
