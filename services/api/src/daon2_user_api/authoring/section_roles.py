"""제안서 소목차가 맡는 것(WO-N17). 목적을 적지 않은 목차에서 소목차마다 다른 것을 쓰게 한다. 같은 사실을 장마다 되풀이하지 않게 하는 표다."""

from __future__ import annotations

import re

# 위에서부터 처음 맞는 것. 제목이 여러 가지를 함께 말하면 더 좁은 쪽이 앞에 온다
_ROLES = (
    (r"사업비|비용|가격|예산|price|cost|budget", "비용을 어떤 항목으로 나누고 무엇을 세어 산정하는지. 금액은 쓰지 않는다"),
    (r"차별|특장|강점|differen", "이 제안이 일하는 방식에서 힘을 주는 것 한두 가지. 다른 곳이나 다른 방법과 견주는 말은 쓰지 않는다"),
    (r"효과|기대|목표|benefit|outcome", "끝난 뒤 어떤 결과를 어떤 방법으로 확인하는지. 효과를 단정하지 않는다"),
    (r"현황|문제|as-is|current", "착수 뒤 무엇을 조사해 현황을 확인하는지. 현재 상태를 짐작하지 않는다"),
    (r"인수|검수|검증|품질|시험|acceptance|quality|test", "무엇을 어떤 기준과 차례로 확인하고, 맞지 않으면 어떻게 고쳐 다시 확인하는지"),
    (r"조직|인력|역할|팀|담당|team|staff|role|assign", "역할마다 맡는 일과 넘겨주고 넘겨받는 것"),
    (r"산출물|결과물|deliverable", "내놓는 문서와 파일마다 무엇을 담고 누가 확인하는지"),
    (r"일정|기간|schedule|timeline|milestone", "기간, 단계의 차례, 단계를 넘어갈 때 확인하는 것"),
    (r"단계|delivery|plan|추진\s*계획|수행\s*계획", "단계마다 넣는 것, 하는 일, 나오는 것"),
    (r"방법론|방법|방안|approach|method|개선\s*방향", "일을 처리하는 방법과 그렇게 하는 차례"),
    (r"범위|대상|scope", "하는 일의 범위와 대상"),
    (r"배경|필요|목적|이해|background|purpose", "이 사업을 왜, 누구를 위해 하는지"),
    (r"제안\s*(?:개요|내용)|핵심|요약|overview|summary", "제안의 핵심 두세 가지를 짧게. 단계와 담당은 다른 소목차가 설명한다"),
)
_COMPILED = tuple((re.compile(pattern, re.IGNORECASE), role) for pattern, role in _ROLES)


def role_of(title: str) -> str:
    """제목이 묻는 것. 표에 없으면 빈 글."""
    return next((role for pattern, role in _COMPILED if pattern.search(title)), "")
