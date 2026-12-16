"""법령 사이트는 틀린 인증키에도 HTTP 200으로 답한다(2026-12-16 실제 응답). 형식 오류가 아니라 인증키 문제로 알린다."""
import json
import time

import pytest

from daon2_user_api.open_law_client import OpenLawClient, OpenLawError, OpenLawSelection

REJECTED = {"result": "사용자 정보 검증에 실패하였습니다.", "msg": "OPEN API 호출 시 사용자 검증을 위하여 정확한 서버장비의 IP주소 및 도메인주소를 등록해 주세요."}


def client(answer, key="oc-key"):
    return OpenLawClient(api_key=key, transport=lambda *_: json.dumps(answer, ensure_ascii=False).encode(), resolver=lambda *_: ("8.8.8.8",))


@pytest.mark.parametrize("call", [lambda c: c.search("민법", 1, time.monotonic() + 5), lambda c: c.read(OpenLawSelection("1", "20250101", None), time.monotonic() + 5)])
def test_rejected_key_is_named(call):
    with pytest.raises(OpenLawError) as caught:
        call(client(REJECTED))
    assert str(caught.value) == "OPEN_LAW_CREDENTIAL_REQUIRED"


def test_other_unknown_answer_stays_a_protocol_error():
    with pytest.raises(OpenLawError) as caught:
        client({"result": "점검 중"}).search("민법", 1, time.monotonic() + 5)
    assert str(caught.value) == "OPEN_LAW_PROTOCOL_INVALID"
