"""질문에 답할 수 있는지 Daon2 answerability_check로 먼저 확인한다(WO-N13).

판정은 Daon2가 한다. 여기서는 질문이 묻는 규칙을 먼저 고르고 그 규칙의 조건을 읽어 부르며, 필요할 때만 고른 규칙으로 좁혀 한 번 더 부른다.
실패하거나 확실하지 않으면 「답할 수 있음」으로 바꾸지 않는다.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Sequence

from .document_coverage import DocumentScope
from .knowledge_connector_service import ConnectorError
from .mcp_client import McpError
from .question_external_evidence import DAON2_APPROVED, DAON2_NOT_READY, REJECTED_CONNECTION, judgment_line, ExternalEvidence, ExternalEvidenceError, _load_plan
from .question_rule_first import AskLlm, Call, Condition, Reading, Rule, Stale, _conditions, _label, _label_units, _plain, _sentence_asks, _usable, list_rules, pick_rules, read_conditions, read_facts, read_published_rule

TOOL = "answerability_check"
DIRECT_TOOL = "ruleset_evaluate"
MISSING_RESULT = "needs_review"
MAX_TERMS = 3
MAX_PACKAGES = 3
RULE_TEXT_LIMIT = 2
CHECK_TERMS = 20
RULE_READ_LIMIT = 10
ATTEMPTS = 2  # 판본이 바뀌면 1회차부터 한 번만 다시 한다
MAX_CHECKS = 2  # answerability_check는 질문 전체(모든 업무 패키지·다시 하기 포함)에서 이만큼만 부른다

ANSWERABLE, MISSING, NO_BASIS, FAILED = "answerable", "missing_facts", "no_approved_basis", "failed"
# 여러 업무 패키지의 결과를 하나로 합칠 때 앞에 있는 것이 이긴다.
CAUTION = (FAILED, MISSING, ANSWERABLE, NO_BASIS)

PROCEDURE_REASON = "procedure_guidance"
DOCUMENT_REASON = "document_guidance"  # 규칙은 사실이 모자라 판정하지 못했고, 승인 문서로 답을 찾는다
_UNSETTLED = ("ambiguous", "not_judged")  # 규칙 고르기가 정해지지 않아 끝난 실패. 연결·형식 실패는 넣지 않는다.
_UNSTATED = {"not_said", "asked_only"}  # 이름 없는 조건은 묻지 않아 말했는지 알 수 없으므로 넣지 않는다

MISSING_PREFIX = "승인된 규칙으로 답하려면 사실을 더 알아야 합니다. 아래 내용을 알려 주세요."
EXCLUDED_PAGE_REASON = "excluded_pages"  # 질문이 말한 쪽이 승인에서 제외된 쪽이다
NO_BASIS_NOTICE = "승인 근거 없음: 이 질문에 답할 승인된 규칙이나 판단 기준이 없습니다."
NOT_JUDGED_NOTICE = "※ 승인된 규칙이 없어 승인 지식에서 찾아 답했습니다. 규칙으로 판정한 답은 아닙니다."
FAILED_NOTICE = "답할 수 있는지 확인하지 못했습니다."
WITHDRAWAL_PERIOD_NOTICE = "※ 승인 약관의 청약철회 기간 안내입니다. 개별 계약의 철회 가능 여부는 확인하지 않았습니다."
PROCEDURE_NOTICE = "※ 절차를 승인 지식에서 찾아 안내했습니다. 규칙으로 판정한 답은 아니며, 개별 계약의 결과는 확인하지 않았습니다."


NOTICE_NAMES = 3  # 답 아래 안내에 적는 조건 이름 수. 더 있으면 「외 N개」로 줄인다.


def document_notice(missing: Sequence[str]) -> str:
    more = f" 외 {len(missing) - NOTICE_NAMES}개" if len(missing) > NOTICE_NAMES else ""
    names = f"(확인하지 못한 사실: {', '.join(missing[:NOTICE_NAMES])}{more})" if missing else ""
    return f"※ 승인 규칙으로는 판정하지 못해{names} 승인 지식에서 찾아 답했습니다. 규칙으로 판정한 답은 아닙니다."


_WITHDRAWAL_PERIOD_QUESTION = re.compile(
    r"(?:청약을\s*철회할\s*수\s*있는\s*기간|청약\s*(?:의\s*)?철회\s*기간)(?:은|이|을)?\s*"
    r"(?:(?:언제까지|며칠|얼마)(?:인가요|입니까|인지|예요)?|알려\s*주세요)?[?.!]?"
)


def is_withdrawal_period_question(question: str) -> bool:
    """계약 사실을 포함하지 않은 일반 기간 문의만 약관 안내로 보낸다."""
    return _WITHDRAWAL_PERIOD_QUESTION.fullmatch(" ".join(question.split())) is not None


# 절차를 묻는 일반 질문. 판단을 묻거나 사정을 말한 질문이 문서만으로 답을 받지 않도록, 빼는 말을 늘어놓지 않고 확실한 문장 모양만 받는다.
_PROCEDURE = r"(?:절차|방법|과정|순서|흐름)"
_REQUEST = r"(?:알려|설명해|안내해|가르쳐)\s*(?:줘요?|주세요|주십시오|주시겠어요|주시겠습니까|주실래요)"
_PROCEDURE_QUESTION = re.compile(
    r"(?P<head>.*?)(?:"
    # 「어떤 절차로 (계약이) 해지되나요」: 묻는 말 뒤에는 짧은 풀이말 하나로 문장이 끝나야 한다.
    rf"(?:어떤|어떠한|무슨)\s*{_PROCEDURE}(?:으로|로|을|를|대로|에\s*따라)\s*(?:[가-힣]{{1,8}}[은는이가을를]\s+)?(?P<verb>[가-힣]{{0,8}})"
    rf"(?:하나요|되나요|거치나요|밟나요|따르나요|지나요|합니까|됩니까|거칩니까|해요|돼요|하죠|되죠|(?:하는|되는|거치는|지는)지\s*{_REQUEST})"
    r"|(?:어떤|어떠한|무슨)\s*(?:절차|과정)[가이]\s*필요(?:한가요|합니까|해요|하죠)"
    # 「절차는 어떻게 되나요」, 「절차를 알려 주세요」, 「절차가 궁금합니다」, 「절차는?」
    rf"|{_PROCEDURE}(?:[은는이가을를]|에\s*(?:대해서?|대하여|관해서?|관하여))?\s*(?:(?:좀|자세히|자세하게|간단히|간략히|쉽게|구체적으로|차례대로|순서대로|단계별로)\s*)*"
    rf"(?:{_REQUEST}|어떻게\s*(?:되나요|됩니까|돼요|되죠)|무엇인가요|무엇입니까|뭔가요|뭐예요|궁금합니다|궁금해요|알고\s*싶어요|알고\s*싶습니다)"
    rf"|{_PROCEDURE}[은는]?)"
)
# 결과를 묻는 말이 있으면 절차가 아니라 판단이다(「어떤 방법으로 수술이 보장되나요」, 「보험금이 지급되는 수술 방법」).
_OUTCOME = re.compile(r"보장|보상|인정|유효|무효|면제|적용|해당|가능|허용|제외|성립|유지|삭감|깎|포함|거절|처리되는")
# 「보험 처리되는 수술 방법」처럼 의료 행위의 방법·과정을 물으면 절차가 아니라 보장 대상을 묻는 것이다.
_MEDICAL = re.compile(r"수술|치료|시술|진단|입원|통원|검사|투약|요양")
_PAID = re.compile(r"(?:지급|지불)(?:되|받|하)|나오|[을를]\s*수\s|수\s*(?:있|없)|(?:^|\s)못|않")
# 앞부분에 사정·사실·다른 물음이 있으면 받지 않는다. 「연체되면」·「부활하려면」·「해지된 계약은」 같은 일반적인 말만 남는다.
_CASE = re.compile(
    r"(?:^|\s)(?:저|제|저희|나|내|우리|본인)(?:[는가의도를]|에게|한테)?(?=\s)|(?:^|\s)(?:제가|내가|저희가)"
    r"|(?:^|\s)(?:남편|아내|와이프|집사람|신랑|배우자(?!형)|아들|딸|자녀|아이|어머니|아버지|엄마|아빠|부모|시어머니|시아버지|장모|장인|할머니|할아버지|동생|언니|오빠|누나|형|친구|고객|지인|가족)(?=님?(?:[은는이가의을를께도\s]))"
    # 문장을 잇거나 끝내는 말. 「최고(催告)」와 「청구서」 같은 이름은 뺀다.
    r"|(?<!최)고(?=[\s,])|(?<!구)(?<!청)(?<!약)(?<!증)(?<!의)서(?=[\s,])|[데니요다만므로라](?=[\s,]|$)|때문|(?:다쳐|아파|걸려|입원해|가입해|당해|연체해|위반해)(?=[\s,])"
    r"|(?:[는은인한된될할]지|여부)|[?.!;\n]"
    # 지난 일을 꾸미는 말. 계약 상태를 가리키는 「해지된·소멸된·실효된」만 받는다.
    r"|(?<!해지)(?<!소멸)(?<!실효)된(?=\s)|[한친긴난린던](?=\s)|(?:받|입|죽|잃|늦|맺|넘)은(?=\s)"
    r"|(?:^|\s)(?:경우|때|뒤|후|중|상태|사람|이후|다음)(?=[에엔는은의인이\s]|$)"
    r"|작년|올해|어제|오늘|그제|지난|최근|이번|얼마\s*전|방금|아까|이미|벌써"
    r"|사고|자살|음주|운전|고의|위반|숨기|속이"
    # 「2명이면」·「30일이 지났으면」·「석 달」처럼 수로 말한 사실. 「1종 계약」·「17조」는 이름이다.
    r"|[0-9]\s*(?:명|인|일|개월|달|년|세|살|회|번|차례|원|만|천|백|억|%|퍼센트|주|시간)"
    r"|(?:^|\s)(?:한|두|세|석|서|네|넉|다섯|여섯|열|스무|일|이|삼|사|오|육|칠|팔|구|십|몇|여러)\s*(?:명|달|개월|년|살|번|차례|주일?)"
)


def _past(text: str) -> bool:
    """지난 일을 말하는 받침 ㅆ(했·됐·었·았)이 있는지. 「있」은 _PAID가 따로 본다."""
    return any("가" <= letter <= "힣" and (ord(letter) - 0xAC00) % 28 == 20 for letter in text)


def is_procedure_question(question: str) -> bool:
    """절차·방법·과정·순서·흐름 하나만 묻는 한 문장이고 말한 사정이 없는지. 확실하지 않으면 False로 두어 기존 규칙 확인 결과를 그대로 쓴다."""
    text = re.sub(r"[?.!\s]+$", "", " ".join(unicodedata.normalize("NFC", question).split()))
    found = _PROCEDURE_QUESTION.fullmatch(text)
    if found is None:
        return False
    head, asked = found["head"], text[found.end("head"):]
    if _OUTCOME.search(text) or _past(head) or _CASE.search(head) or _PAID.search(head):
        return False
    if re.search(r"방법|과정|흐름", asked) and _MEDICAL.search(text):
        return False
    return not re.search(r"(?:방법|과정|흐름).*지급", asked)  # 「어떤 절차로 지급되나요」는 받고 「어떤 방법으로 지급되나요」는 받지 않는다


_WITHDRAWAL_RECEIPT_CLAUSE = re.compile(
    r"제\d+조\[청약의철회\]①계약자는보험증권을받은날부터(\d+)일이내에그청약을철회(?:\(撤回\))?할수있습니다\."
    r"다만,전문금융소비자\(단체보험계약자,주권상장법인제외\)가체결한계약은청약을철회할수없습니다\."
)
_WITHDRAWAL_APPLICATION_CLAUSE = re.compile(
    r"②제1항에도불구하고청약한날부터(\d+)일\(단,전화를통해가입하는계약중계약자의나이가만(\d+)세이상인계약은"
    r"(\d+)일\)이초과된계약은청약을철회할수없습니다\."
)


def withdrawal_period_answer(evidence: Sequence[ExternalEvidence]) -> tuple[str, ExternalEvidence] | None:
    """같은 승인 약관에 기본 기간·전화 예외 조항이 완전하면 그 수치와 관계로 기간을 안내한다."""
    if len(evidence) != 1:
        return None
    source = evidence[0]
    text = "".join(unicodedata.normalize("NFC", source.text).split())
    receipt = _WITHDRAWAL_RECEIPT_CLAUSE.search(text)
    application = _WITHDRAWAL_APPLICATION_CLAUSE.search(text, receipt.end()) if receipt else None
    if receipt is None or application is None:
        return None
    receipt_days = int(receipt.group(1))
    application_days, age, extended_days = map(int, application.groups())
    if not 0 < receipt_days <= application_days < extended_days or age <= 0:
        return None
    answer = (
        f"보험증권을 받은 날부터 {receipt_days}일 이내이면서 청약한 날부터 {application_days}일 이내에 철회할 수 있습니다. "
        f"다만 전화로 가입한 만 {age}세 이상 계약자는 청약일부터 {extended_days}일 이내가 적용됩니다. "
        "보험증권 수령일 기준과 해당 청약일 기준의 두 기간 중 먼저 도래하는 날까지 철회해야 합니다. "
        "전문금융소비자(단체보험계약자, 주권상장법인 제외)가 체결한 계약은 청약을 철회할 수 없습니다."
    )
    return answer, source
# N06: 승인 근거 없음 뒤 문서로 답할 때만 답 쓰기 지시에 더한다. 비슷한 말이 든 다른 보장으로 「네」를 말하지 않게 한다.
NO_BASIS_ANSWER_RULE = (
    "No approved rule decides this question, so the answer can come only from document evidence. "
    "Do not start the answer with yes or no (네/예/아니요/아니오, 됩니다/안 됩니다), because no approved rule decided it; "
    "describe what the cited evidence says about the exact situation asked about. Evidence about a different coverage, "
    "party or situation that only shares words with the question, such as liability for damage caused to others when the "
    "question asks about one's own loss, does not answer it and is not a part of it: then return insufficient=true and "
    "cited_chunk_ids=[]. If the evidence directly answers only part of the question, answer that part with citations."
)
# 절차 질문을 문서로 답할 때 NO_BASIS_ANSWER_RULE 대신 쓴다. 질문에 사정이 섞여 있어도 그 결과를 결론 내지 않게 한다.
PROCEDURE_ANSWER_RULE = (
    "The user asks how a procedure works in general, and no approved rule has decided any individual case. "
    "Describe only the steps, order, required notices, periods and conditions that the cited evidence states for exactly that procedure. "
    "Never conclude whether something is paid, covered, valid, terminated or allowed in the user's own case, even if the question mentions a situation, "
    "and do not start the answer with yes or no (네/예/아니요/아니오, 됩니다/안 됩니다). "
    "If the question actually asks for such a decision, or asks which surgery, treatment, accident or situation is paid, covered, reduced or excluded, or the evidence describes only a different procedure, return insufficient=true and cited_chunk_ids=[]. "
    "If the evidence covers only some of the steps, describe those steps with citations and say that the rest was not found."
)
# A05·A08·A10: 규칙이 사실 부족으로 멈췄을 때 NO_BASIS_ANSWER_RULE 대신 쓴다. 빠졌다는 조건 이름은 넘기지 않는다. 묻지 않은 옆 규칙의 조건이거나
# 이미 말한 사실일 수 있어, 넘기면 모델이 그것을 모르는 것으로 받아들인다. 말하지 않은 사실에 달린 답은 한쪽을 고르지 않고 조건별로 말한다.
MISSING_ANSWER_RULE = (
    "No approved rule has decided this question, so the answer can come only from document evidence. "
    "Take the situation exactly as the user's words describe it, and never assume a fact the user did not say. "
    "Answer only if the cited evidence itself states the outcome for that situation. State that outcome together with every condition, period and exception "
    "the same evidence attaches to it. "
    # M06: 근거가 모두 같은 원칙을 말하는데 「특약마다 다르다」고만 답했다.
    "Begin with the general outcome the evidence states, then its exceptions. Say that the outcome differs between documents or products only when their stated outcomes really differ; "
    "then say how they differ instead of choosing one. "
    # M03·M04: 옆 항목의 단서를 이 항목의 예외로, 다른 보장의 기준을 일반 기준으로 말했다.
    "Attach an exception or proviso only to the item it is written under: a proviso of a neighbouring numbered item is not an exception to this one. "
    "A criterion that belongs to one particular coverage or rider is not a general rule: name that coverage when you state it, or leave it out if the question is not about it. "
    "If the outcome depends on a fact the user did not say, never pick one side: say which fact decides it and what the evidence states for each case (…이면 …). "
    "If the evidence is about a different coverage, party or situation, or does not state the outcome, return insufficient=true and cited_chunk_ids=[]. "
    "Do not start the answer with yes or no (네/예/아니요/아니오, 됩니다/안 됩니다)."
)
# M02: 위 지시로 쓴 답이 버려지면 되묻기 전에 MISSING_ANSWER_RULE 대신 넣어 같은 근거로 한 번 더 답한다. 문서만 볼 때처럼 바로 답하게 하되 모르는 사실을 지어내지는 않게 한다.
DOCUMENT_AGAIN_RULE = (
    "Answer the question directly from the cited document evidence, as an ordinary document question. "
    "Describe what the evidence says about the subject asked about, together with the conditions, periods and exceptions written for it. "
    "Attach an exception or proviso only to the item it is written under: a proviso of a neighbouring numbered item is not an exception to this one. "
    "A criterion that belongs to one particular coverage or rider is not a general rule: name that coverage when you state it, or leave it out if the question is not about it. "
    "If the result depends on a fact the user did not say, do not assume it or pick one side: say what the evidence states for each case. "
    "If the evidence answers only part of the question, answer that part and say what the evidence does not settle. "
    "Evidence about a different coverage, party or situation that only shares words with the question does not answer it and is not a part of it. "
    "If no evidence states anything about the exact coverage and situation asked about, return insufficient=true and cited_chunk_ids=[]. "
    "Do not start the answer with yes or no (네/예/아니요/아니오, 됩니다/안 됩니다)."
)
# 45절: 승인 근거 없음 뒤 문서로 답할 때만 더한다. 본문에 「한화생명 … 82쪽」처럼 문서 이름·쪽수를 잘못 짝지었다(근거 칩은 맞음).
# merge_evidence가 근거 앞에 「[문서명 N쪽]」을 붙이므로 숫자 검사는 이 잘못 짝짓기를 막지 못한다. 이 지시가 유일한 방어다.
DOCUMENT_SOURCE_RULE = (
    "The cited documents and their pages are shown to the reader separately, so do not write document names, page numbers or "
    "article numbers in the answer text. If the answer must refer to one, copy the document name, page and article exactly as "
    "they appear together in the same piece of evidence, and never attach a page or article from one document to another. "
    # 53절: 「(인용: ext-…, 첨부)」를 본문에 적어 찌꺼기가 남거나 답 글 안전장치에 막혔다.
    "Do not write citation notes such as (인용: …) or (출처: …), or evidence IDs in the answer text, and do not call the evidence an attachment (첨부); "
    "list the evidence you used only in the citation field (cited_chunk_ids)."
)
# 38절: 규칙 판정으로 답할 때만 답 쓰기 지시에 더한다. 판정 근거의 「사용한 사실: 이름 = 값」 줄이 답에 그대로 옮겨졌다.
# 41절: 지시만으로는 3개 중 1개가 여전히 옮겨 적어 근거 줄도 「질문에서 확인한 내용: 이름은 값」으로 바꿨다.
JUDGED_ANSWER_RULE = (
    "The approved evidence has a line starting with 질문에서 확인한 내용 that restates facts read from the question. "
    "Do not copy that line or the words 질문에서 확인한 내용 into the answer, do not write facts as name = value, and do not describe the evidence "
    "itself; write in plain words what the evidence decides for the question, using only numbers and units that appear in the "
    "evidence, exactly as written."
)
# 답 글 안전장치(WO-N13-answer-guard-design.md, A안). 지시문을 어긴 답이 화면에 닿지 않게 코드로 한 번 더 본다.
GUARD_FAILED_NOTICE = "답 글을 만들지 못했습니다. 잠시 뒤 다시 질문해 주세요."
# 「네 가지」·「예:」처럼 숫자·예시로 쓴 첫머리는 거르지 않도록, 「네」·「예」 뒤에는 문장부호나 끝만 받는다.
_OPEN_MARKS = r"\s*(?:[-•]\s+|\d+[.)]\s+|>\s*)?[*_\"'“‘「『(\[]*"
_CLOSE = r"[*_\"'”’」』)\]]*"
_YES_NO_OPENER = re.compile(
    rf"{_OPEN_MARKS}(?:(?:네|예){_CLOSE}(?=[,.!?，、。…~]|$)|(?:아니요|아니오|아뇨|안\s*됩니다|됩니다){_CLOSE}(?=[\s,.!?，、。…~]|$))"
)
_ASCII_WORD = r"(?<![A-Za-z0-9_])"
_INTERNAL_VALUE = re.compile(
    r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}"
    rf"|{_ASCII_WORD}(?i:(?:condition|rule|ruleset|criterion|chunk|cited_chunk|document_version|concept)_ids?)(?![A-Za-z0-9_])"
    r"|[\"'`“‘][a-z]+(?:_[a-z]+)*_ids?[\"'`”’]\s*[:=]"
    r"|[\"'`“‘](?:TRUE|FALSE)[\"'`”’]"
)


# 화면 N05: 인용 번호 지우기(strip_citation_labels)가 번호만 지우고 남긴 인용 키 이름. 줄 끝에 값 없이 남은 것만 지운다.
_DANGLING_CITATION_KEY = re.compile(
    r"[ \t]*[(\[（【]?[ \t]*[*_]*(?<![A-Za-z0-9_])(?:cited_)?chunk_ids?[*_]*[ \t]*[:=：][*_]*[\s\[\]()（）【】,.;。]*$", re.IGNORECASE)


def strip_dangling_citation_key(answer: str) -> str:
    """판정 흐름 답 끝에 값 없이 남은 「cited_chunk_ids:」를 지운다. 값이 남아 있으면 그대로 두어 answer_guard가 거른다."""
    return _DANGLING_CITATION_KEY.sub("", answer).rstrip()


# M02 화면: 근거는 따로 보이는데 답 끝에 「[인용 근거]」 제목과 쪽 번호 목록을 또 적었다(DOCUMENT_SOURCE_RULE을 어김).
_EVIDENCE_NAME = r"(?:인용|근거|출처)(?:[ \t]*(?:근거|자료|문서|출처|목록))*"
_EVIDENCE_LEAD = r"(?:(?:주요|핵심|관련|참고한|사용한|사용된|인용한|인용된)[ \t]+)*"
_CLOSING_EVIDENCE = re.compile(
    rf"\n[ \t]*(?:#+[ \t]*[*_]*{_EVIDENCE_LEAD}{_EVIDENCE_NAME}[*_]*[ \t]*[:：]?"
    rf"|[*_]*[\[【(][ \t]*{_EVIDENCE_LEAD}{_EVIDENCE_NAME}[ \t]*[\]】)][*_]*[ \t]*[:：]?"
    rf"|\*\*{_EVIDENCE_LEAD}{_EVIDENCE_NAME}[ \t]*[:：]?\*\*[ \t]*[:：]?"
    rf"|{_EVIDENCE_LEAD}{_EVIDENCE_NAME}[ \t]*[:：])[ \t]*(?P<items>(?:\n[^\n]*)*)$")
_EVIDENCE_ITEM = re.compile(r"[ \t]*(?:(?:[-*•·]|\d{1,2}[.)])[ \t]+.*|[^\n]*\d[ \t]*(?:쪽|조)[^\n]*)")

# M06: 근거 제목 아래에 조건이나 예외를 적으면 그것은 답의 내용이다. 조건을 뜻하는 말을 찾지 않고, 남은 낱말이 모두 문서를 가리키는 말일 때만 지운다. 애매하면 남긴다.
_ARTICLE_TITLE = re.compile(r"[ \t]*[(\[【]([^()\[\]【】]*)[)\]】]")
_CITED_ARTICLE = re.compile(r"제?[ \t]*\d+(?:[ \t]*-[ \t]*\d+)*[ \t]*조(?:의[ \t]*\d+)?(?![가-힣]{2})")
_CITED_PLACE = re.compile(
    r"제[ \t]*\d+[ \t]*(?:관|장|절|항|호)|별표[ \t]*\d+(?:-\d+)?"
    r"|\d+(?:[ \t]*[-~∼,·][ \t]*\d+)*[ \t]*(?:쪽|페이지|p(?![a-z]))|(?<![a-z])p{1,2}\.?[ \t]*\d+", re.IGNORECASE)
# 조항 번호 뒤 괄호는 조항 제목 모양일 때만 자리로 본다: 「보험금을 지급하지 않는 사유」, 「특약의 소멸」. 나이 말고 숫자가 있거나 결과·조건을 말하면 내용이다.
_TITLE_SHAPE = re.compile(r"(?:[가-힣·,]+[ \t]+)*[가-힣·,]*(?:사유|손해|경우|때|계약|범위|의무|정의|목적|방법|절차|서류|기준|환급금)|(?:[가-힣·,]+[ \t]+)*[가-힣]+의[ \t]+[가-힣]+(?:[ \t]*등)?")
_STATES_OUTCOME = re.compile(
    r"다만|(?<![가-힣])단(?![가-힣])|하면|되면|[가-힣](?<![되하않있없니])(?:은|는|만|도)[ \t]|(?<![가-힣])(?:시|후|안|내)(?![가-힣])|예외|존속|유지|면책|배제|제외|가능|불가|거절|감액|삭감|미적용|지속")
# 상품 이름에 든 괄호와 나이: 「상해보험(만15세 이하)」, 「100세보장」
_PRODUCT_TERM = re.compile(
    r"\d+[ \t]*세[ \t]*(?:보장|만기|형)|\((?![ \t]*(?:다만|단[ \t,]))(?:무|무배당|갱신형?|비갱신형?|만?[ \t]?\d+[ \t]?세[ \t]?(?:이하|이상|미만)|\d+종|[ⅠⅡⅢIVX]+)\)(?=[ \t]*[가-힣A-Za-z0-9]*(?:보험|특약|약관))")
_DOCUMENT_WORD = re.compile(
    r"[가-힣A-Za-z0-9]*(?:약관|보험|특약|설명서|방법서|요약서|안내서|분류표|증권|별표|문서|자료|감독규정)(?:\.[a-z]{3,4})?"
    r"|[가-힣A-Za-z]+(?:생명|화재|해상|손해보험)|(?:상|보험업|민|근로기준|의료)법|무배당|표준|보통|특별|\(무\)|20\d\d년(?:도|판)?|\d{1,2}월|단서|본문|와|과|및|의|상단|하단|표|각주", re.IGNORECASE)
_SHORT_LABEL = re.compile(r"(?:[가-힣]+(?<![은는이가도만을를에서로며])[ \t]+){1,3}(?:규정|조항|관련)")


def _names_only_a_place(line: str) -> bool:
    if len(line) > 300 or _EVIDENCE_ITEM.fullmatch(line) is None:
        return False
    if _INTERNAL_VALUE.search(line):  # 내부 값은 빼고 본다. 내용이 남으면 줄을 두어 answer_guard가 그 답을 버리고 다시 답하게 한다
        line = _INTERNAL_VALUE.sub(" ", re.sub(r"[(\"'`]*[A-Za-z_]+_ids?[\"'`]*[ \t]*(?:[:=][ \t]*[\"'`]?[A-Za-z0-9_.-]+[\"'`]?)?\)?", " ", line))
    text = re.sub(r"^[ \t]*(?:[-*•·]|\d{1,2}[.)])[ \t]+|[*_`\"'“”‘’「」『』]", "", line)
    left, at = "", 0
    for found in _CITED_ARTICLE.finditer(text):
        left, at = left + text[at:found.start()] + " ", found.end()
        title = _ARTICLE_TITLE.match(text, at)
        if title:
            named = re.sub(r"만?[ \t]*\d+[ \t]*세[ \t]*", "", title[1]).strip()
            if not _TITLE_SHAPE.fullmatch(named) or _STATES_OUTCOME.search(named):
                return False
            at = title.end()
    left = _PRODUCT_TERM.sub(" ", _CITED_PLACE.sub(" ", left + text[at:])).strip(" \t,.;:：/·-")
    if re.search(r"[:：;→]", left):
        return False  # 「대상: 결과」 꼴은 내용이다
    left = re.sub(r"[ \t]*\(([^()]*)\)$", lambda found: "" if _SHORT_LABEL.fullmatch(found[1].strip()) and not _STATES_OUTCOME.search(found[1]) else found[0], left)  # 「약관 (효력 상실 규정)」의 짧은 설명
    left = _SHORT_LABEL.sub(lambda found: found[0] if _STATES_OUTCOME.search(found[0]) else " ", left)
    return all(_DOCUMENT_WORD.fullmatch(word) for word in re.split(r"[ \t,/·-]+", left) if word)


# 근거 목록이 지워진 뒤 그 목록을 가리키는 말만 남은 마지막 줄(M09 화면 「이 기준은 다음 증거들에서 동일하게 확인됩니다.」). 다른 내용이 섞인 줄은 맞지 않는다.
_LIST_WORD = r"(?:증거|근거|자료|출처|문서)들?"
_POINTS_AT_LIST = re.compile(
    rf"\n[ \t]*(?:(?:(?:이|위|해당|이러한)[ \t]*(?:기준|내용|사항|규정|조건)(?:은|는|이|가)?[ \t]+)?(?:다음|아래)(?:의)?[ \t]+{_LIST_WORD}에서[ \t]+(?:(?:동일하게|모두|함께|각각)[ \t]+)?확인(?:됩니다|할 수 있습니다)"
    rf"|(?:관련[ \t]+|인용한[ \t]+)?{_LIST_WORD}(?:은|는)[ \t]+(?:다음|아래)(?:과|와)[ \t]+같습니다)[ \t]*[.:：]?[ \t]*$")


def strip_closing_evidence_list(question: str, answer: str) -> str:
    """문서 대답 끝의 근거 제목과 목록을 지운다. 목록이 문장으로 내용을 말하거나, 조건·예외를 적었거나, 근거를 물었거나, 그것이 답의 전부이면 그대로 둔다."""
    if re.search(r"근거|출처|인용", question):
        return answer
    pointing = _POINTS_AT_LIST.search(answer)
    if pointing and answer[:pointing.start()].strip():
        return answer[:pointing.start()].rstrip()
    found = _CLOSING_EVIDENCE.search(answer)
    if not found or not answer[:found.start()].strip():
        return answer
    items = [line for line in found["items"].split("\n") if line.strip()]
    if all(_names_only_a_place(line) for line in items):
        return answer[:found.start()].rstrip()
    return answer


def without_yes_no(answer: str) -> str:
    """첫머리의 예/아니오만 뗀다(「네, 적용됩니다」→「적용됩니다」). 그 말뿐이면 빈 글이 된다."""
    found = _YES_NO_OPENER.match(answer)
    return re.sub(r"^[*_\s,.!?，、。…~]+", "", answer[found.end():]) if found else answer


def answer_guard(answer: str, *, searched: bool) -> str | None:
    """화면에 내보내면 안 되는 답이면 걸린 종류를, 아니면 None. 내부 값은 모든 판정 흐름 답에서, 예/아니오 첫마디는 문서 대답에서만 본다."""
    if not answer.strip():
        return "empty"  # 인용 키만 쓴 답을 지우고 나면 남는 것이 없다
    if _INTERNAL_VALUE.search(answer):
        return "internal_value"
    if searched and _YES_NO_OPENER.match(answer):
        return "yes_no_opener"
    return None


def shown_document_answer(question: str, answer: str, *, reason: str | None) -> str:
    """문서로 답한 글을 화면에 내보낼 모양으로 다듬는다."""
    answer = strip_closing_evidence_list(question, strip_dangling_citation_key(answer))
    # 규칙이 정하지 않은 예/아니오는 보이지 않되, 근거로 말한 문장까지 버려 다시 묻지 않는다(A05).
    return without_yes_no(answer) if reason == DOCUMENT_REASON else answer


def discarded_because(question: str, generated, *, reason: str | None) -> str | None:  # type: ignore[no-untyped-def]
    """문서로 답한 결과를 보여 주지 않는 까닭. 보여 줄 수 있으면 None. 답 글은 담지 않는다."""
    if generated.insufficient:
        return "insufficient"
    if generated.repaired:
        return "repaired"
    return answer_guard(shown_document_answer(question, generated.answer, reason=reason), searched=True)


FAILED_HINTS = {
    "no_terms": "질문에 무엇에 대한 것인지 나타내는 말을 넣어 다시 질문해 주세요.",
    "too_many_packages": f"업무 패키지를 {MAX_PACKAGES}개 이하로 선택하고 다시 질문해 주세요.",
    "ambiguous": "한 번에 하나씩 더 구체적으로 질문해 주세요.",
    "LIMIT_EXCEEDED": "관련 규칙이 너무 많거나 요청이 몰렸습니다. 질문을 더 구체적으로 쓰거나 잠시 뒤 다시 질문해 주세요.",
    # 질문 하나의 판정 확인 횟수를 다 썼다. 업무 패키지가 많거나 확인 중 규칙 판본이 바뀐 경우다.
    "check_limit": "질문 하나에 할 수 있는 판정 확인 횟수를 넘었습니다. 업무 패키지를 줄이거나 잠시 뒤 다시 질문해 주세요.",
    "not_judged": "질문에 맞는 승인 규칙은 찾았지만 이 질문에 대한 판정을 확인할 수 없습니다. 담당자에게 확인해 주세요.",
}
FAILED_DEFAULT_HINT = "잠시 뒤 다시 질문해 주세요."

EXTRACT_SYSTEM = (
    "You are a term extractor. Never answer the user and never ask the user anything. "
    "kind is how the message must be handled: "
    "\"rule\" (the default) for every question about what applies, is allowed, required, covered, paid, valid, who is responsible or entitled, when or how something is decided or treated, "
    "and for a message that only supplies facts for such an earlier question; "
    "\"other\" only for an explicit request to summarize, define a word, list or find documents, write or edit text, or for small talk. When unsure, use \"rule\". "
    "terms are 1 to 3 short nouns naming the specific subject of the message, most specific first, each copied exactly as written there or in the earlier question, without particles or endings. "
    "Give at least one term for \"rule\". Never use words so general that they fit almost any question of that business field. Never translate, rephrase or invent a term. "
    "follow_up is true only when an earlier question is shown and the message answers the facts requested there; a message that asks a new question is not a follow_up. "
    'Return one JSON object with exactly one key, "answer". Its value must be a string containing the result as JSON, with no other words. Examples: '
    'message "회의실을 주말에 쓰려면 예약 승인이 필요한가요?" gives {"answer":"{\\"kind\\":\\"rule\\",\\"terms\\":[\\"회의실\\",\\"주말\\"],\\"follow_up\\":false}"}; '
    'message "회의실 안내문을 요약해줘" gives {"answer":"{\\"kind\\":\\"other\\",\\"terms\\":[\\"회의실\\"],\\"follow_up\\":false}"}.'
)
CRITERIA_SYSTEM = (
    "You are a criterion selector. Never answer the user and never ask the user anything. From the listed criterion titles choose only those that deal with exactly what the question asks. "
    "Sharing only a general word with the question is not enough. If none does, return an empty list. "
    'Return one JSON object with exactly one key, "answer". Its value must be a string containing the choice as JSON, with no other words. Example: '
    '{"answer":"{\\"related\\":[\\"C1\\"]}"}.'
)


class PreCallNotAllowed(RuntimeError):
    """외부 전송 정책이 확인용 LLM 호출 자체를 허용하지 않는다."""


class CheckLimit(Exception):
    """질문 전체의 answerability_check 한도를 다 썼다."""


def check_budget() -> list[int]:
    """질문 하나에 한 번 만들어 모든 업무 패키지에 같은 것을 넘긴다."""
    return [MAX_CHECKS]


@dataclass(frozen=True, slots=True)
class Extraction:
    judgment: bool
    terms: tuple[str, ...]
    follow_up: bool
    replies: tuple[tuple[tuple[str, ...], str], ...] = ()  # (앱이 물은 사실 이름들, 그에 이어 답한 말)


@dataclass(frozen=True, slots=True)
class Verdict:
    state: str
    missing: tuple[str, ...] = ()
    judged: int = 0
    unjudged: int = 0
    evidence: tuple[ExternalEvidence, ...] = ()
    reason: str | None = None
    trace: Mapping[str, Any] = field(default_factory=dict)
    searched: bool = False  # 승인 규칙이 없어 승인 지식에서 찾은 내용으로 답한다(규칙 판정이 아니다).
    unstated: bool = False  # 규칙 조건에 대해 질문이 말한 사실이 하나도 없어 판정하지 못했다(연결·형식 실패는 아니다).
    stated: bool = False  # 조건에 대해 말한 것이 있다(값을 받지 못한 경우 포함)
    direct: bool = False  # 고른 규칙만 바로 판정했다. 다른 규칙이 몇 개 걸리는지는 찾지 않았다.
    asked: tuple[str, ...] = ()  # 되묻는 조건(missing)을 쓰는 규칙
    unanswered: str = ""  # 문서에서도 답을 찾지 못했을 때 보여 줄 원래 안내(절차 질문, 사실이 모자란 질문)

    @property
    def blocking(self) -> bool:
        return self.state != ANSWERABLE and not self.searched

    def disclosure(self) -> str:
        if self.reason == "withdrawal_period_guidance":
            return WITHDRAWAL_PERIOD_NOTICE
        if self.searched and self.reason == PROCEDURE_REASON:
            return PROCEDURE_NOTICE
        if self.searched and self.reason == DOCUMENT_REASON:
            return document_notice(self.missing)
        return NOT_JUDGED_NOTICE if self.searched else self.unjudged_notice()

    def unjudged_notice(self) -> str:
        if self.direct:
            return f"※ 질문과 직접 관련된 규칙 {self.judged}개로 판정했습니다. 다른 규칙은 판정하지 않았으며, 결론에 영향을 줄 수 있습니다."
        return (f"※ 질문과 직접 관련된 규칙 {self.judged}개로 판정했습니다. 함께 검색된 다른 규칙 {self.unjudged}개는 판정하지 않았으며, 결론에 영향을 줄 수 있습니다."
                if self.unjudged else "")

    def notice(self) -> str:
        """답변 모델 없이 끝낼 때 보여 줄 문장. 내부 키는 넣지 않는다."""
        if self.reason == EXCLUDED_PAGE_REASON:
            return self.unanswered
        if self.state == NO_BASIS:
            return NO_BASIS_NOTICE
        if self.state == MISSING:
            lines = [MISSING_PREFIX, *(f"- {name}" for name in self.missing)]
            if not self.missing:
                lines.append("- 질문한 상황을 더 자세히 적어 주세요.")
            notice = self.unjudged_notice()
            return "\n".join([*lines, *(["", notice] if notice else [])])
        return f"{FAILED_NOTICE} {FAILED_HINTS.get(self.reason or '', FAILED_DEFAULT_HINT)}"


class GatedEvidence(tuple):  # type: ignore[type-arg]
    """승인 근거 묶음에 판정 결과와 실제로 한 호출을 함께 들고 다닌다."""

    verdict: Verdict | None
    pre_called: bool
    packages: tuple[str, ...]
    mcp_used: bool = False  # 이 질문에서 선택한 MCP를 확인했는가(WO-N14)
    mcp_failed: tuple[str, ...] = ()
    documents: DocumentScope | None = None  # 고른 업무 패키지의 승인 문서와 승인 범위

    @classmethod
    def of(cls, evidence: Sequence[ExternalEvidence], verdict: Verdict | None, pre_called: bool = False, packages: Sequence[str] = ()) -> "GatedEvidence":
        out = cls(evidence)
        out.verdict, out.pre_called, out.packages = verdict, pre_called, tuple(packages)
        return out


def parse_extraction(raw: str | None, message: str) -> Extraction | None:
    """용어는 질문에 글자 그대로 있는 것만 쓴다. 읽을 수 없으면 None."""
    loaded = _load_plan(raw) if isinstance(raw, str) else None
    if not isinstance(loaded, Mapping) or loaded.get("kind") not in {"rule", "other"}:
        return None
    source = _plain(message)

    def written(rows: Any) -> tuple[str, ...]:
        found: dict[str, str] = {}
        for item in rows if isinstance(rows, list) else []:
            if isinstance(item, str) and item.strip() and len(item) <= 200 and _plain(item) in source:
                found.setdefault(_plain(item), item.strip())
        return tuple(found.values())

    return Extraction(loaded["kind"] == "rule", written(loaded.get("terms"))[:MAX_TERMS], loaded.get("follow_up") is True)


def _asks(message: str) -> list[bool]:
    rows = re.findall(r"(?:[^?!.\n]|\.(?=\S))+[?!.]*", unicodedata.normalize("NFKC", message))
    return [_sentence_asks(row) for row in rows if row.strip()]


def standalone_question(message: str) -> bool:
    """모든 문장이 묻는 문장이면 앞 요청에 대한 답이 아니라 새 질문이다."""
    rows = _asks(message)
    return bool(rows) and all(rows)


def pending_questions(history: Sequence[tuple[str, str]]) -> tuple[str, ...]:
    """바로 앞 답이 사실을 물은 안내였다면 그 안내를 부른 질문과 그 뒤의 답들. 더 앞의 다른 질문은 넣지 않는다."""
    found: list[str] = []
    for asked, answered in reversed(history):
        if not answered.startswith(MISSING_PREFIX):
            break
        found.insert(0, asked)
        if any(_asks(asked)):
            break
    return tuple(found)


def reply_rows(history: Sequence[tuple[str, str]], pending: Sequence[str], message: str) -> tuple[tuple[tuple[str, ...], str], ...]:
    """되물은 안내마다 물은 사실의 이름과 사용자가 이어 답한 말."""
    notices = [answered for _, answered in history[len(history) - len(pending):]]
    names = [tuple(line[2:].strip() for line in notice.splitlines() if line.startswith("- ")) for notice in notices]
    return tuple(zip(names, [*pending[1:], message]))


def extraction_prompt(message: str, pending: Sequence[str], requested: str = "") -> str:
    lines = ["[앞선 질문]", *pending, "", "[앞서 요청한 사실]", requested, ""] if pending else []
    return "\n".join([*lines, "[이번 메시지]", message.strip()])


def failed(reason: str | None = None) -> Verdict:
    return Verdict(FAILED, reason=reason, trace={"state": FAILED, "reason": reason or ""})


def combine(verdicts: Sequence[Verdict]) -> Verdict:
    """업무 패키지별 결과를 가장 조심스러운 하나로 합친다."""
    if not verdicts:
        return failed()
    state = next(item for item in CAUTION if any(v.state == item for v in verdicts))
    same = [v for v in verdicts if v.state == state]
    if len(verdicts) == 1:
        return verdicts[0]
    traces = [dict(v.trace) for v in verdicts]
    # 다른 패키지가 답할 수 있다고 판정했거나 거기서 사실을 말했으면 「말한 사실 없음」이 아니다.
    unstated = (state in (FAILED, MISSING) and all(v.unstated or v.state == NO_BASIS for v in verdicts) and not any(v.stated for v in verdicts))
    return Verdict(state, tuple(dict.fromkeys(name for v in same for name in v.missing)), sum(v.judged for v in same), sum(v.unjudged for v in same),
                   tuple(item for v in same for item in v.evidence), same[0].reason, {**same[0].trace, "packages": len(traces), "package_states": [t.get("state", "") for t in traces]}, unstated=unstated, direct=any(v.direct for v in same))


def _checked(result: Mapping[str, Any]) -> Mapping[str, Any]:
    """판정 응답이 스스로 맞는지 본다. 어긋나면 실패로 본다."""
    rulesets, criteria, missing, state = result.get("rulesets"), result.get("criteria"), result.get("missing_facts"), result.get("state")
    if result.get("provenance") != DAON2_APPROVED or not all(isinstance(item, list) for item in (rulesets, criteria, missing)):
        raise ValueError
    if any(not isinstance(row, Mapping) or not isinstance(row.get("ruleset_id"), str) or row.get("published") is not True for row in rulesets):  # type: ignore[union-attr]
        raise ValueError
    review = any(row.get("result") not in {"satisfied", "not_satisfied"} for row in rulesets)  # type: ignore[union-attr]
    consistent = {ANSWERABLE: not review and not missing and bool(rulesets or criteria), MISSING: review, NO_BASIS: not rulesets and not criteria and not missing}
    if not isinstance(state, str) or not consistent.get(state, False):
        raise ValueError
    return result


def _version(row: Mapping[str, Any]) -> tuple[Any, ...]:
    return row["ruleset_id"], row.get("revision"), row.get("package_id"), row.get("package_version")


def _expected(rule: Rule) -> dict[str, Any]:
    return {"ruleset_id": rule.ruleset_id, "revision": rule.revision, "package_id": rule.package_id, "package_version": rule.package_version}


def _recheck(call: Call, request: Mapping[str, Any], expected: Sequence[Mapping[str, Any]]) -> Mapping[str, Any]:
    """고른 규칙만 같은 용어와 사실로 다시 판정한다. 다른 규칙이나 판본이 오면 받지 않는다."""
    try:
        second = _checked(call(TOOL, {**request, "ruleset_ids": [row["ruleset_id"] for row in expected]}))
    except McpError as error:
        if error.code in {"NOT_FOUND", *DAON2_NOT_READY}:
            raise Stale from None
        raise
    if {_version(row) for row in second["rulesets"]} != {_version(row) for row in expected}:
        raise Stale
    return second


def _missing_keys(formal: Mapping[str, Any], trace: Sequence[str]) -> list[str]:
    """확인 필요 결론을 바꿀 수 있는 빠진 사실만 뽑는다. Daon2 answerability_check와 같은 규칙이다.

    흔적은 조건마다 1건이고, 조건이 모두 맞을 때만 예외 조건이 이어진다. 거짓으로 정해진 조건이 있는 묶음의 빠진 사실은 결론을 바꾸지 못한다.
    """
    items, prefix = iter(trace), "missing_fact:"
    groups = [[next(items, "") for _ in formal.get("if") or ()]]
    if not any(item.startswith(prefix) for item in groups[0]):
        groups = [[next(items, "") for _ in exception.get("conditions") or ()] for exception in formal.get("unless") or ()]
    return list(dict.fromkeys(item[len(prefix):] for group in groups if not any(entry.endswith(":not_matched") for entry in group)
                              for item in group if item.startswith(prefix)))


def _judge_directly(call: Call, rules: Sequence[Rule], facts: Mapping[str, Any], names: Mapping[str, str | None]) -> Mapping[str, Any]:
    """고른 규칙만 ruleset_evaluate로 판정해 answerability_check와 같은 모양으로 돌려준다.

    두 도구는 같은 판정기를 쓴다. answerability_check는 판정에 쓰지 않는 비슷한 말 찾기를 기다리느라 한 번에 45초까지 걸린다(2026-12-25 실측).
    """
    try:
        answer = call(DIRECT_TOOL, {"ruleset_ids": [rule.ruleset_id for rule in rules], "facts": [{"key": key, "value": value} for key, value in facts.items()]})
    except McpError as error:
        if error.code == "NOT_FOUND":
            raise Stale from None
        raise
    found = answer.get("results")
    if answer.get("provenance") != DAON2_APPROVED or not isinstance(found, list) or [row.get("ruleset_id") for row in found] != [rule.ruleset_id for rule in rules]:
        raise ValueError
    rows, missing = [], {}
    for rule, row in zip(rules, found):
        if (row.get("revision"), row.get("package_version")) != (rule.revision, rule.package_version):
            raise Stale
        if row.get("result") not in {"satisfied", "not_satisfied", MISSING_RESULT}:
            raise ValueError
        rows.append({**row, "name": rule.name, "package_id": rule.package_id})
        if row["result"] != MISSING_RESULT:
            continue
        formal = read_published_rule(call, rule)["formal"]
        used = {value for item in formal.get("if") or () for value in (item.get("subject"), item.get("reference")) if value}
        for key in _missing_keys(formal, row["resolution_trace"]):
            entry = missing.setdefault(key, {"key": key, "name": names[key] if key in names else _label(call, key), "required_by": []})
            entry["required_by"].append({"ruleset_id": rule.ruleset_id, "revision": rule.revision, "part": "condition" if key in used else "exception"})
    state = MISSING if any(row["result"] == MISSING_RESULT for row in rows) else ANSWERABLE
    return _checked({"state": state, "rulesets": rows, "criteria": [], "missing_facts": list(missing.values()), "provenance": answer["provenance"]})


def _criteria_prompt(message: str, titles: Sequence[str]) -> str:
    return "\n".join(["[질문]", message, "", "[판단 기준]", *(f"- C{i}: {title}" for i, title in enumerate(titles, start=1))])


def _related_criteria(criteria: Sequence[Any], message: str, ask: AskLlm) -> list[Any]:
    """규칙 없이 판단 기준만 나왔을 때, 질문과 직접 관련된 기준만 남긴다. 확인하지 못하면 남기지 않는다."""
    rows = [row for row in criteria if isinstance(row, Mapping) and isinstance(row.get("title"), str) and row["title"]]
    if not rows:
        return []
    raw = ask(CRITERIA_SYSTEM, _criteria_prompt(message, [row["title"] for row in rows]))
    loaded = _load_plan(raw) if isinstance(raw, str) else None
    picked = loaded.get("related") if isinstance(loaded, Mapping) else None
    known = {f"C{i}" for i in range(1, len(rows) + 1)}
    if not isinstance(picked, list) or any(not isinstance(item, str) or item not in known for item in picked):
        return []
    return [row for i, row in enumerate(rows, start=1) if f"C{i}" in picked]


# 규칙이 정한 결과(then)를 글로 적는 동작 종류와 문장. 드문 종류가 하나라도 있으면 어색하거나 일부만 적히므로 줄을 넣지 않는다.
RESULT_PHRASES = {"EXCLUDE": "을(를) 지급·적용하지 않는다", "ASSERT": "이(가) 성립한다", "REQUIRE": "이(가) 요구된다"}
RESULT_UNITS = ("년", "개월", "월", "주", "일", "시간", "세", "회", "%", "원", "만원", "명", "개", "건")
_UNIT_IN_NAME = re.compile(r"\((?:[^()]*\s)?(" + "|".join(re.escape(unit) for unit in sorted(RESULT_UNITS, key=len, reverse=True)) + r")\)\s*$")
_CODE_LIKE = re.compile(r"^[A-Za-z0-9_\-:.]+$")
# 이름 끝 괄호가 「설명 + 빈칸 단위」(예: 「(재해일·진단확정일부터 년)」)이면 값을 빈칸에 채워 적는다(A07 표현).
_BLANK_UNIT_IN_NAME = re.compile(r"^(?P<base>[^()]+?)\s*\((?P<phrase>[^()]*\S)\s+(?P<unit>" + "|".join(re.escape(unit) for unit in sorted(RESULT_UNITS, key=len, reverse=True)) + r")\)\s*$")


class _Unnamed(Exception):
    """결과를 읽을 수 있는 글로 적을 수 없다."""


def _target_label(call: Call, key: str, names: dict[str, str]) -> str:
    if key not in names:
        try:
            found = call("ontology_get_concept", {"concept_id": key})
        except McpError as error:
            if error.code == REJECTED_CONNECTION:
                raise  # 토큰 거절은 다른 경로처럼 연결 확인 안내로 올린다
            raise _Unnamed from None
        except (ConnectorError, ExternalEvidenceError, Stale):
            raise _Unnamed from None
        label = found.get("label") if found.get("provenance") == DAON2_APPROVED and found.get("concept_id") == key else None
        if not isinstance(label, str) or not label.strip():
            raise _Unnamed
        names[key] = label.strip()
    return names[key]


def _result_value(value: Any, label: str) -> str:
    """숫자와 한글 낱말만 보인다. 이름 끝 괄호나 이름에서 읽은 단위를 붙여 답의 「2년」이 답 글 검사를 통과하게 한다."""
    if isinstance(value, bool):
        return _fact_text(value)
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, (int, float)):
        found = _UNIT_IN_NAME.search(label)
        # 이름에서 짐작한 「원」은 붙이지 않는다(만원 단위일 수 있다). 이름 끝 괄호에 적힌 단위는 그대로 쓴다.
        units = {found.group(1)} if found else _label_units(label) - {"원", "만원"}
        return f"{value}{next(iter(units))}" if len(units) == 1 else str(value)
    if isinstance(value, str) and 0 < len(value.strip()) <= 40 and re.search(r"[가-힣]", value) and not _CODE_LIKE.match(value.strip()):
        return value.strip()
    raise _Unnamed


def _rule_result(call: Call, rule: Mapping[str, Any], row: Mapping[str, Any]) -> list[str]:
    """A07: 충족이고 예외가 없을 때만 규칙이 정한 결과를 적는다. 목적만으로는 결론(예: 2년 이내)을 알 수 없는 규칙이 있다.

    동작 하나라도 글로 적을 수 없으면(드문 종류, 이름 없음, 코드 같은 값) 일부만 적어 전부처럼 읽히지 않게 줄 전체를 뺀다.
    """
    if row.get("result") != "satisfied" or row.get("applied_exception_ids"):
        return []
    formal = rule.get("formal")
    actions = formal.get("then") if isinstance(formal, Mapping) else None
    if not isinstance(actions, list) or not actions:
        return []
    names: dict[str, str] = {}
    parts = []
    try:
        for action in actions:
            if not isinstance(action, Mapping) or not isinstance(action.get("target"), str):
                raise _Unnamed
            kind = action.get("action_type")
            if kind not in {"SET_VALUE", *RESULT_PHRASES}:
                raise _Unnamed
            label = _target_label(call, action["target"], names)
            if kind == "SET_VALUE":
                parameters = action.get("parameters")
                value = parameters.get("value") if isinstance(parameters, Mapping) else None
                if value is None:
                    raise _Unnamed  # 값 없이 「정해진다」만으로는 결론이 되지 않는다
                blank = _BLANK_UNIT_IN_NAME.match(label)
                shown = _result_value(value, label)
                # 「(단위: 만원)」처럼 단위만 알리는 괄호는 빈칸이 아니다(검토 Minor D).
                if blank and not blank["phrase"].startswith("단위") and not isinstance(value, bool) and shown.endswith(blank["unit"]) and shown[: -len(blank["unit"])].replace(".", "", 1).isdigit():
                    parts.append(f"「{blank['base'].strip()}」은(는) 「{blank['phrase']} {shown}」이다")
                else:
                    parts.append(f"「{label}」은(는) 「{shown}」이다")
            else:
                parts.append(f"「{label}」{RESULT_PHRASES[kind]}")
    except _Unnamed:
        return []
    return [f"규칙이 정한 결과: {' 그리고 '.join(parts)}"]


def _rule_text(call: Call, row: Mapping[str, Any]) -> list[str]:
    try:
        rule = call("ruleset_get", {"ruleset_id": row["ruleset_id"]})
    except (McpError, ConnectorError, ExternalEvidenceError, Stale):
        return []
    if rule.get("provenance") != DAON2_APPROVED or rule.get("published") is not True or rule.get("revision") != row.get("revision"):
        return []
    purpose = [f"규칙 목적: {rule['purpose']}"] if isinstance(rule.get("purpose"), str) and rule["purpose"] else []
    return [*purpose, *_rule_result(call, rule, row)]


def _fact_text(value: Any) -> str:
    return "예" if value is True else "아니오" if value is False else str(value)


def _with_topic(name: str) -> str:
    """41절: 「이름 = 값」 대신 「이름은 값」으로 적는다. 마지막 글자의 받침으로 은/는을 고르고, 한글이 아니면 둘 다 적는다."""
    name = name.strip() or "이름 없는 조건"  # 검토: 빈 이름·끝 공백이 「은(는) 1」·「수 은(는)」으로 보였다
    last = name[-1:]
    if not "가" <= last <= "힣":
        return f"{name}은(는)"
    return name + ("은" if (ord(last) - ord("가")) % 28 else "는")


def _fact_phrase(name: str, value: Any) -> str:
    """50절: 예/아니오 값은 「보험수익자 지정은 아니오」가 어색해 이름 끝에 「여부」를 붙인다(이름에 이미 「여부」·「유무」가 있거나 「있음」·「없음」으로 끝나면 그대로)."""
    name = name.strip()
    # 검토: 「… 여부(장해 미평가 대상)」처럼 「여부」가 이름 가운데 있거나 「유무」면 또 붙이지 않는다.
    # 52절: 「간병인 있음」·「부작용 없음」은 이미 예/아니오로 읽혀 「있음 여부」로 만들지 않는다.
    if (isinstance(value, bool) and name and "여부" not in name and "유무" not in name
            and not name.endswith(("있음", "없음"))):
        name += " 여부"
    return f"{_with_topic(name)} {_fact_text(value)}"


# W03: 일반 지시문은 「확인되지 않은 부분과 필요한 자료를 말하라」고 해서 미충족 판정이 「추가 자료가 필요」로 끝났다.
# 판정이 곧 결론이라는 뜻을 근거 글에 적는다. 모든 답 쓰기 연결이 같은 근거 글을 받으므로 지시문마다 고치지 않는다.
# 근거 글은 인용 본문으로 저장되어 사용자에게도 보이므로 모델에게 내리는 명령이 아니라 판정을 읽는 설명으로 쓴다.
# W03 화면(6ede94d4): 「이 규칙에 따른」 없이 「통지 의무가 발생하지 않습니다」로 넓혔다. 판정 범위를 이번에 판정한 규칙으로 적는다.
JUDGMENT_GUIDE = ("판정 읽는 법: 위 결과가 이 질문에 대한 이 규칙의 결론이며, 이 결론에는 추가 자료가 필요하지 않다. "
                  "미충족은 이번에 판정한 이 규칙이 질문 상황에 적용되지 않는다는 뜻일 뿐, 다른 의무·권리·예외가 없다는 뜻은 아니다.")


def _evidence(call: Call, make: Callable[..., ExternalEvidence], result: Mapping[str, Any], used: str) -> tuple[ExternalEvidence, ...]:
    found = []
    for index, row in enumerate(result["rulesets"]):
        name = row.get("name") if isinstance(row.get("name"), str) and row["name"] else "승인 규칙"
        lines = [f"승인 규칙 판정: {name}", judgment_line(row.get("result"), row.get("applied_exception_ids")), f"질문에서 확인한 내용: {used}"]
        lines += _rule_text(call, row) if index < RULE_TEXT_LIMIT else []
        found.append(make(f"규칙 판정 · {name}", row["ruleset_id"], f"answerability-rev-{row.get('revision')}", "\n".join([*lines, JUDGMENT_GUIDE]), 0.9))
    if found:
        # A04: 판정된 규칙이 있으면 판단 기준은 넣지 않는다. 제목만 있는 기준이 판정처럼 보여 모델이 결론을 내지 못했다.
        return tuple(found)
    for row in result["criteria"]:
        if isinstance(row, Mapping) and isinstance(row.get("criterion_id"), str) and isinstance(row.get("title"), str):
            found.append(make(f"규칙 판정 · {row['title']}", row["criterion_id"], f"criterion-rev-{row.get('revision')}", f"승인 판단 기준: {row['title']}\n질문에서 확인한 내용: {used}", 0.8))
    return tuple(found)


def _fits_every_rule(call: Call, rows: Sequence[Mapping[str, Any]], facts: Mapping[str, Any]) -> bool:
    """Daon2는 종류가 다른 값을 「불충족」으로 확정한다. 판정된 규칙 모두가 그 값을 쓸 수 있는지 본다."""
    if not facts:
        return True
    if len(rows) > RULE_READ_LIMIT:
        return False
    for row in rows:
        rule = call("ruleset_get", {"ruleset_id": row["ruleset_id"]})
        if rule.get("provenance") != DAON2_APPROVED or rule.get("published") is not True or not isinstance(rule.get("formal"), Mapping):
            raise ValueError
        if rule.get("revision") != row.get("revision"):
            raise Stale
        if any(item["subject"] in facts and not _usable(facts[item["subject"]], item) for item in _conditions(rule["formal"])):
            return False
    return True


SET_ASIDE_KINDS = {"SET_VALUE", "ASSERT", "REQUIRE"}


def _targets(call: Call, row: Mapping[str, Any]) -> tuple[set[str], set[str]] | None:
    """규칙이 정한 결과의 대상과 동작 종류. 읽지 못하면 None(좁히지 않는다)."""
    try:
        rule = call("ruleset_get", {"ruleset_id": row["ruleset_id"]})
    except McpError as error:
        if error.code == REJECTED_CONNECTION:
            raise
        return None
    except (ConnectorError, ExternalEvidenceError, Stale):
        return None
    if rule.get("provenance") != DAON2_APPROVED or rule.get("published") is not True or rule.get("revision") != row.get("revision"):
        return None
    formal = rule.get("formal")
    actions = formal.get("then") if isinstance(formal, Mapping) else None
    if not isinstance(actions, list) or not actions:
        return None
    targets, kinds = set(), set()
    for action in actions:
        if not isinstance(action, Mapping) or not isinstance(action.get("target"), str) or not action["target"] or not isinstance(action.get("action_type"), str):
            return None
        targets.add(action["target"])
        kinds.add(action["action_type"])
    return targets, kinds


def _facts_of(rows: Sequence[Any], rules: Sequence[Rule]) -> list[Any]:
    """빠진 사실 가운데 이 규칙들이 쓰는 것만 남긴다."""
    wanted = {rule.ruleset_id for rule in rules}

    def used(row: Any) -> bool:
        sources = row.get("required_by") if isinstance(row, Mapping) else None
        return isinstance(sources, list) and any(isinstance(source, Mapping) and source.get("ruleset_id") in wanted for source in sources)

    return [row for row in rows if used(row)]


def _set_aside(call: Call, result: Mapping[str, Any], results: Mapping[str, str]) -> tuple[Mapping[str, Any], str] | str:
    """A05: 고른 규칙 2개 중 하나(A)는 예외 없이 충족이고, 다른 하나(B)는 질문이 말하지 않은 B의 조건 사실 때문에만 확인 필요일 때
    (A, B 이름)을 돌려준다. 결과 대상이 겹치거나 B가 허용 목록 밖의 동작을 가지면 B가 A의 결론을 바꿀 수 있어 좁히지 않는다.
    좁히지 않으면 멈춘 조건을 낱말로 돌려준다(감사 기록용, 값·인용 없음). 설계: docs/work_orders/WO-N13-A05-narrowing-design.md"""
    rows = result["rulesets"]
    if result["state"] != MISSING or len(rows) != 2 or not result["missing_facts"]:
        return "rows"
    satisfied = [row for row in rows if row.get("result") == "satisfied" and not row.get("applied_exception_ids")]
    pending = [row for row in rows if row.get("result") == "needs_review"]
    if len(satisfied) != 1 or len(pending) != 1:
        return "rows"
    main, other = satisfied[0], pending[0]
    for fact in result["missing_facts"]:
        sources = fact.get("required_by") if isinstance(fact, Mapping) else None
        if not isinstance(sources, list) or not sources:
            return "fact_source"
        if any(not isinstance(source, Mapping) or source.get("ruleset_id") != other["ruleset_id"] or source.get("part") != "condition" for source in sources):
            return "fact_source"
        if results.get(str(fact.get("key"))) != "not_said":
            return "fact_not_unsaid"  # 질문이 그 사실을 묻거나 코드 검사로 버린 경우: 질문이 B를 묻고 있을 수 있다
    main_targets, other_targets = _targets(call, main), _targets(call, other)
    if main_targets is None or other_targets is None:
        return "targets_unread"
    if main_targets[0] & other_targets[0]:
        return "targets_overlap"
    if not other_targets[1] <= SET_ASIDE_KINDS:  # 제외(EXCLUDE)와 모르는 동작은 A의 결론을 뒤집을 수 있다
        return "action_kind"
    name = other.get("name") if isinstance(other.get("name"), str) and other["name"] else "승인 규칙"
    return main, name


def check_package(call: Call, make: Callable[..., ExternalEvidence], extraction: Extraction, message: str, ask: AskLlm, budget: list[int] | None = None, initial_rules: Sequence[Rule] | None = None, direct: bool = False) -> Verdict:
    """업무 패키지 하나를 확인한다. 어떤 실패든 FAILED로 끝난다(토큰 거절만 연결 확인 안내로 올린다).

    budget은 질문 전체가 함께 쓰는 answerability_check 남은 횟수다(check_budget). 다 쓰면 부르지 않고 실패로 끝낸다.
    direct면 규칙을 골랐을 때 그 규칙만 바로 판정하고, 맞는 규칙이 없으면 바로 승인 지식 검색으로 넘긴다. 고르지 못했을 때만 answerability_check를 부른다.
    """
    checks, said = [0], [False]
    left = budget if budget is not None else check_budget()
    trace: dict[str, Any] = {"narrowed": False, "candidates": 0, "pick": "", "chosen": [], "fact_names": [], "condition_results": [], "term_labels": [], "unresolved_terms": 0,
                             "terms": list(extraction.terms), "llm_calls": 0, "truncated": 0}

    def counted(tool: str, arguments: Mapping[str, Any]) -> Mapping[str, Any]:
        if tool == TOOL:
            if left[0] < 1:
                raise CheckLimit
            left[0] -= 1
            checks[0] += 1
        return call(tool, arguments)

    def counted_ask(system: str, text: str) -> str | None:
        trace["llm_calls"] += 1
        raw = ask(system, text)
        trace["truncated"] += isinstance(raw, str) and _load_plan(raw) is None and not raw.rstrip().endswith("}")
        return raw

    def done(state: str, **values: Any) -> Verdict:
        trace.update(state=state, checks=checks[0], reason=values.get("reason") or "")
        unstated = (state == MISSING or values.get("reason") in _UNSETTLED) and said[0] is False
        return Verdict(state, trace=dict(trace), unstated=unstated, stated=said[0], direct=bool(trace.get("direct")), **values)

    def attempt(rules: Sequence[Rule] | None) -> Verdict:
        trace.update(narrowed=False, chosen=[], fact_names=[], condition_results=[])
        trace.pop("direct", None)
        trace.pop("set_aside", None)
        trace.pop("set_aside_skip", None)
        bodies: dict[str, Mapping[str, Any]] = {}

        def listed_call(tool: str, arguments: Mapping[str, Any]) -> Mapping[str, Any]:
            """목록을 읽은 뒤의 호출. 같은 규칙은 한 번만 읽고, 그사이 준비 안 됨이 되면 처음부터 다시 한다."""
            key = str(arguments.get("ruleset_id")) if tool == "ruleset_get" else ""
            if key in bodies:
                return bodies[key]
            try:
                found = counted(tool, arguments)
            except McpError as error:
                if error.code in DAON2_NOT_READY:
                    raise Stale from None
                raise
            if key:
                bodies[key] = found
            return found

        pick = pick_rules(list_rules(counted) if rules is None else rules, message, counted_ask)
        trace.update(pick=pick.kind, chosen=[rule.name for rule in pick.rules])
        conditions: list[Condition] = read_conditions(listed_call, pick.rules)
        rule_text = " ".join(f"{rule.name} {rule.purpose}" for rule in pick.rules)
        reading: Reading = read_facts(conditions, message, counted_ask, extraction.replies, rule_text)
        said[0] = any(result not in _UNSTATED for result in reading.results.values())  # 받지 못한 값도 「말했다」로 본다
        facts, labels = reading.facts, {item.key: item.label or "" for item in conditions}
        labels_or_none = {item.key: item.label for item in conditions}
        trace.update(fact_names=[labels[key] for key in facts], condition_results=[f"{labels[key] or '이름 없음'}: {result}" for key, result in reading.results.items()])
        if reading.rereads:  # 사실 읽기를 다시 물은 조건(흔들림 기록). 값과 인용은 넣지 않는다.
            trace["fact_rereads"] = [f"{labels[key] or '이름 없음'}: {seen}" for key, seen in reading.rereads.items()]
        # 말한 사실의 승인 이름을 용어에 더한다. 용어를 못 뽑았으면 고른 규칙의 조건 이름을 쓴다.
        named = [labels[key] for key in facts] if extraction.terms else [label for label in labels.values() if label]
        terms = list(dict.fromkeys([*extraction.terms, *named]))[:CHECK_TERMS]
        if not terms:
            return done(FAILED, reason="no_terms")
        request = {"terms": terms, "facts": [{"key": key, "value": value} for key, value in facts.items()]}
        if direct and pick.kind == "none":
            return done(NO_BASIS)
        if direct and pick.kind == "chosen":
            first = _judge_directly(listed_call, pick.rules, facts, labels_or_none)
            trace["direct"] = True
        else:
            first = _checked(listed_call(TOOL, request))
        resolved = first.get("resolved_terms")
        trace.update(candidates=len(first["rulesets"]), term_labels=list(dict.fromkeys(str(row.get("label")) for row in resolved if isinstance(row, Mapping)))[:20] if isinstance(resolved, list) else [],
                     unresolved_terms=len(first["unresolved_terms"]) if isinstance(first.get("unresolved_terms"), list) else 0)
        if first["state"] == NO_BASIS:
            if pick.kind != "chosen":
                return done(NO_BASIS)
            # M09: 질문 원문으로 고른 규칙이 있는데 용어로는 승인 근거를 못 찾았다. 문서 검색으로 넘기면 판정 없이 「예」를 말하므로,
            # 고른 규칙으로 한 번만 다시 묻고 그래도 판정이 없으면 「판정을 확인할 수 없음」으로 끝낸다.
            trace["narrowed"] = True
            try:
                first = _recheck(listed_call, request, [_expected(rule) for rule in pick.rules])
            except Stale:
                return done(FAILED, reason="not_judged")
            if first["state"] == NO_BASIS:
                return done(FAILED, reason="not_judged")
        result = first
        unjudged = 0
        if first["rulesets"]:
            if pick.kind == "none":
                return done(NO_BASIS)  # 낮추기만 한다. 질문과 무관한 규칙으로 답하거나 되묻지 않는다.
            if pick.kind == "ambiguous" and first["state"] == ANSWERABLE:
                return done(FAILED, reason="ambiguous")
            if pick.kind == "chosen":
                expected = [_expected(rule) for rule in pick.rules]
                wanted = {row["ruleset_id"] for row in expected}
                judged = {row["ruleset_id"] for row in first["rulesets"]}
                if {_version(row) for row in first["rulesets"] if row["ruleset_id"] in wanted} - {_version(row) for row in expected}:
                    raise Stale
                same = judged == wanted
                kept = same if first["state"] == MISSING else same or (wanted <= judged and _fits_every_rule(listed_call, first["rulesets"], facts))
                if not kept:
                    trace["narrowed"] = True
                    unjudged = len(judged - wanted)
                    result = _recheck(listed_call, request, expected)  # 고른 규칙과 판본만 받는다(판정된 규칙 = 고른 규칙)
                # A05 화면: 첫 판정에 고르지 않은 규칙이 섞여 다시 판정을 거치는 경우가 많다. 첫 판정이든 다시 판정이든
                # 고른 2개만의 결과가 「사실 빠짐」이면 같은 조건으로 좁힌다. Daon2는 더 부르지 않는다.
                if len(wanted) == 2 and result["state"] == MISSING and {row["ruleset_id"] for row in result["rulesets"]} == wanted:
                    aside = _set_aside(listed_call, result, reading.results)
                    if isinstance(aside, str):
                        trace["set_aside_skip"] = aside
                    else:
                        # Daon2가 이미 낸 A의 판정 줄만 남긴다. B는 판정하지 않은 규칙으로 알린다.
                        trace.update(narrowed=True, set_aside=[f"{aside[1]}: other_rule_missing_only"])
                        unjudged += 1
                        result = {**result, "state": ANSWERABLE, "rulesets": [aside[0]], "missing_facts": []}
        if result["state"] == MISSING:
            rows = result["missing_facts"]
            trace["missing_total"] = len(rows)
            if pick.kind == "ambiguous":
                # 규칙을 하나로 정하지 못하면 걸린 규칙 전부의 조건이 온다(M02: 87개). 질문과 이어진다고 고른 규칙의 조건만 알린다.
                rows = _facts_of(rows, pick.guessed)
            missing = tuple(dict.fromkeys(row["name"] for row in rows if isinstance(row, Mapping) and isinstance(row.get("name"), str) and row["name"]))
            trace["missing_names"] = list(missing)
            asked = tuple(dict.fromkeys(str(source["ruleset_id"]) for row in rows if isinstance(row, Mapping) and isinstance(row.get("required_by"), list)
                                        for source in row["required_by"] if isinstance(source, Mapping) and source.get("ruleset_id")))
            if pick.kind == "ambiguous":  # 같은 조건을 쓰는 다른 규칙이 아니라 고른 규칙 때문에 묻는다
                asked = tuple(rule.ruleset_id for rule in pick.guessed if rule.ruleset_id in asked)
            return done(MISSING, missing=missing, asked=asked, judged=len(result["rulesets"]), unjudged=unjudged)
        if not result["rulesets"]:
            related = _related_criteria(result["criteria"], message, counted_ask)
            trace.update(criteria_found=len(result["criteria"]), criteria_related=len(related))
            if not related:
                return done(NO_BASIS)
            result = {**result, "criteria": related}
        # 질문에서 확인한 말을 함께 적는다. 「= 200」만 있으면 답의 「200일」이 답 글 검사에서 근거 없는 수량으로 막힌다(A03).
        used = ", ".join(_fact_phrase(labels[key], value) + (f" (질문의 말: 「{reading.quotes[key]}」)" if reading.quotes.get(key) else "")
                         for key, value in facts.items()) or "없음"
        return done(ANSWERABLE, judged=len(result["rulesets"]), unjudged=unjudged, evidence=_evidence(listed_call, make, result, used))

    try:
        for index in range(ATTEMPTS):
            try:
                return attempt(initial_rules if index == 0 else None)
            except Stale:
                continue
        return done(FAILED, reason="stale")
    except CheckLimit:
        return done(FAILED, reason="check_limit")
    except McpError as error:
        if error.code == REJECTED_CONNECTION:
            raise
        return done(NO_BASIS) if error.code in DAON2_NOT_READY else done(FAILED, reason=error.code)
    except ConnectorError as error:
        return done(FAILED, reason=error.code)
    except (ExternalEvidenceError, PreCallNotAllowed, ValueError, KeyError, TypeError, AttributeError):
        return done(FAILED, reason="invalid")


__all__ = ["Extraction", "GatedEvidence", "Verdict", "PreCallNotAllowed", "check_package", "combine", "parse_extraction",
           "pending_questions", "reply_rows", "extraction_prompt", "failed", "standalone_question"]
