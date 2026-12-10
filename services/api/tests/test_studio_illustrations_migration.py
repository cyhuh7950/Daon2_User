"""0093: 능력이 없거나 글 생성뿐인 그림 모델에만 image_generation을 준다(사람이 고친 행은 그대로)."""
import re
from pathlib import Path

VERSIONS = Path(__file__).parents[1] / "migrations" / "versions"
UP = (VERSIONS / "0093_studio_illustrations.sql").read_text(encoding="utf-8")
DOWN = (VERSIONS / "0093_studio_illustrations_downgrade.sql").read_text(encoding="utf-8")


def test_0093_chains_after_0092():
    migration = (VERSIONS / "0093_studio_illustrations.py").read_text(encoding="utf-8")
    assert "revision = '0093'" in migration and "down_revision = '0092'" in migration
    assert "0093_studio_illustrations_downgrade.sql" in migration


def test_0093_updates_only_unset_non_overridden_rows_matching_image_names():
    assert UP.count("UPDATE system_provider_models") == 1
    assert "cardinality(effective_capabilities) = 0" in UP and "NOT override_applied" in UP
    # 글 생성으로만 잘못 표시된 그림 모델도 고치고, 행이 바뀌므로 catalog_version을 올린다.
    assert "effective_capabilities = ARRAY['text_generation']::text[]" in UP
    assert "catalog_version = catalog_version + 1" in UP and "catalog_version = catalog_version + 1" in DOWN
    assert UP.index("OR effective_capabilities") < UP.index("AND NOT override_applied")
    for pattern in ("'gemini-%-image%'", "'%-image-preview'", "'imagen-%'"):
        assert pattern in UP and pattern in DOWN
    assert "regexp_replace(model_id, '^models/', '')" in UP


def _like(pattern: str, name: str) -> bool:
    return re.fullmatch(re.escape(pattern).replace("%", ".*"), name) is not None


def test_0093_name_rule_matches_python_rule():
    from daon2_user_api.provider_catalog import image_capabilities

    patterns = re.findall(r"LIKE '([^']+)'", UP)
    assert len(patterns) == 3
    for name in ("gemini-3-pro-image", "models/imagen-4.0-generate-001", "x-image-preview",
                 "gemini-2.5-flash", "gpt-4o", "imagen"):
        sql_match = any(_like(p, re.sub(r"^models/", "", name.lower())) for p in patterns)
        assert sql_match == bool(image_capabilities(name)), name


def test_0093_creates_user_preferences_and_org_policy_tables_with_checks_defaults_and_rls():
    assert "CREATE TABLE user_studio_image_preferences" in UP and "CREATE TABLE studio_image_policy" in UP
    user = UP[UP.index("CREATE TABLE user_studio_image_preferences"):UP.index("CREATE TABLE studio_image_policy")]
    policy = UP[UP.index("CREATE TABLE studio_image_policy"):]
    assert "on_failure text NOT NULL DEFAULT 'skip' CHECK (on_failure IN ('skip','stop'))" in user
    assert "inspect boolean NOT NULL DEFAULT true" in user
    assert "max_images int NOT NULL DEFAULT 10 CHECK (max_images BETWEEN 1 AND 200)" in user
    assert "PRIMARY KEY (tenant_id, actor_id)" in user
    assert "tenant_id text PRIMARY KEY" in policy and "updated_by text" in policy
    assert "max_images int NOT NULL DEFAULT 20 CHECK (max_images BETWEEN 1 AND 200)" in policy
    for table in ("user_studio_image_preferences", "studio_image_policy"):
        assert f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY" in UP
        assert f"ON {table} TO daon_app" in UP
    # 되돌리기는 표를 거꾸로 지우고 능력 되돌림은 그대로 둔다.
    assert DOWN.index("DROP TABLE studio_image_policy") < DOWN.index("DROP TABLE user_studio_image_preferences")
    assert "UPDATE system_provider_models" in DOWN
