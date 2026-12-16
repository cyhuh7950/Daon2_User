"""이관 0099: MCP 연결 등록부와 법령 알림 함수(WO-N14). 실제 실행은 test_mcp_connections_postgres.py가 확인한다."""
import importlib.util
from pathlib import Path

VERSIONS = Path(__file__).resolve().parents[1] / "migrations" / "versions"
SQL = (VERSIONS / "0099_mcp_connections.sql").read_text(encoding="utf-8")


def module():
    spec = importlib.util.spec_from_file_location("m0099", VERSIONS / "0099_mcp_connections.py")
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


def test_chain_and_precondition():
    assert (module().revision, module().down_revision) == ("0099", "0098")
    assert "<>'0098'" in SQL and "rolsuper" in SQL and "FORCE ROW LEVEL SECURITY" in SQL


def test_downgrade_restores_the_original_law_functions():
    original = module().previous_functions()
    assert original.count("CREATE OR REPLACE FUNCTION public.") == len(module().LAW_FUNCTIONS) == 6
    assert original.count("www.law.go.kr") == 12 and "CREATE FUNCTION" not in original
