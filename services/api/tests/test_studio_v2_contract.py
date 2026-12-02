"""Studio v2 OpenAPI 계약(studio-v2.openapi.json)과 실제 라우트의 일치 검사."""
import json
import tempfile
import unittest
from pathlib import Path

from daon2_user_api.audit import AuditEventStore
from daon2_user_api.authorization import AuthorizationService, SqliteAuthorizationRepository
from daon2_user_api.runtime import RuntimeDependencies, RuntimeSettings, create_app
from test_identity_support import POLICY_VERSION, create_service

CONTRACT = Path(__file__).resolve().parents[3] / "packages" / "contracts" / "openapi" / "v1" / "studio-v2.openapi.json"


class StudioV2ContractTests(unittest.TestCase):
    def test_contract_matches_registered_routes(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "runtime.sqlite3"
            audit = AuditEventStore()
            identity, identity_repository, _, clock = create_service(db, audit_store=audit)
            repository = SqliteAuthorizationRepository(db)
            authorization = AuthorizationService(repository=repository, audit_store=audit, clock=clock, identity_service=identity)
            dependencies = RuntimeDependencies(
                settings=RuntimeSettings.for_test(database_path=db, policy_version=POLICY_VERSION), identity_service=identity,
                authorization_service=authorization, audit_store=audit, identity_repository=identity_repository,
                authorization_repository=repository, studio_v2_service=object(), knowledge_connector_service=object())
            app = create_app(dependencies)
            actual = set()
            for route in app.routes:
                path = getattr(route, "path", "")
                # 문서 템플릿 경로(WO-N11 ③-0)도 이 계약에 둔다(작성 기능의 일부).
                if "/notebooks/{notebook_id}/studio" in path or "/document-templates" in path:
                    for method in getattr(route, "methods", ()):
                        if method not in {"HEAD", "OPTIONS"}:
                            actual.add((method.lower(), path))
            dependencies.close()
        contract = json.loads(CONTRACT.read_text(encoding="utf-8"))
        declared = {(method, path) for path, item in contract["paths"].items() for method in item}
        self.assertEqual(actual, declared)

    def test_authoring_review_request_matches_review_body(self):
        # WO-N12 작업 3: 확인 단계 목차·목표 분량. 만든 OpenAPI의 요청 모양이 라우트 본문(ReviewBody)과 같아야 한다.
        from daon2_user_api.studio_v2_routes import ReviewBody

        contract = json.loads(CONTRACT.read_text(encoding="utf-8"))
        schema = contract["components"]["schemas"]["StudioV2AuthoringReviewRequest"]
        self.assertEqual(set(schema["properties"]), set(ReviewBody.model_fields))
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(schema["properties"]["outline"]["maxItems"], 400)
        self.assertEqual((schema["properties"]["target_pages"]["minimum"], schema["properties"]["target_pages"]["maximum"]), (1, 300))
        session = contract["components"]["schemas"]["StudioV2AuthoringSession"]["properties"]
        self.assertLessEqual({"outline", "outline_meta", "outline_alloc", "outline_estimate", "progress", "target_pages"}, set(session))
        self.assertIn("raised", session["outline_estimate"]["properties"])

    def test_authoring_control_request_matches_control_body(self):
        # WO-N12 작업 7: 장표 하나 다시 쓰기(slide_no)·잎 다시 기획(replan). 요청 모양이 라우트 본문(ControlBody)과 같아야 한다.
        from daon2_user_api.studio_v2_routes import ControlBody

        contract = json.loads(CONTRACT.read_text(encoding="utf-8"))
        schema = contract["components"]["schemas"]["StudioV2AuthoringControlRequest"]
        self.assertEqual(set(schema["properties"]), set(ControlBody.model_fields))
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(schema["properties"]["action"]["enum"], ["pause", "resume", "reopen", "redo", "material", "replan"])
        self.assertEqual((schema["properties"]["slide_no"]["minimum"], schema["properties"]["slide_no"]["maximum"]), (1, 300))
        self.assertIn("glossary", contract["components"]["schemas"]["StudioV2AuthoringSession"]["properties"])

    def test_authoring_outline_request_matches_outline_body(self):
        # WO-N12 작업 10: 멈춘 상태 목차 바꾸기. units(지금 동작)와 outline(목차 세션) 중 정확히 하나.
        from daon2_user_api.studio_v2_routes import OutlineBody

        contract = json.loads(CONTRACT.read_text(encoding="utf-8"))
        schema = contract["components"]["schemas"]["StudioV2AuthoringOutlineRequest"]
        self.assertEqual(set(schema["properties"]), set(OutlineBody.model_fields))
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(schema["required"], ["expected_revision"])
        self.assertEqual(schema["properties"]["units"]["maxItems"], 60)
        self.assertEqual(schema["properties"]["outline"]["maxItems"], 400)
        self.assertEqual(len(schema["oneOf"]), 2)
        receipt = contract["components"]["schemas"]["StudioV2AuthoringControlReceipt"]["properties"]
        self.assertEqual(receipt["removed_locked"], {"type": "array", "items": {"type": "string"}})


if __name__ == "__main__":
    unittest.main()
