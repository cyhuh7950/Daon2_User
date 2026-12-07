"""WO-N13 규칙을 먼저 고르고 조건을 하나씩 읽는 시험."""
from __future__ import annotations

import json
import unittest

from daon2_user_api.mcp_client import McpError
from daon2_user_api.question_rule_first import Condition, Rule, Stale, list_rules, pick_rules, read_conditions, read_facts

APPROVED = "EXPERT_APPROVED"


def row(n, **over):
    return {"ruleset_id": f"r{n}", "revision": 1, "name": f"규칙{n}", "purpose": f"목적{n}", "package_id": "pk", "package_version": 3, "published": True, **over}


def page(rows, cursor=None, provenance=APPROVED):
    return {"rulesets": rows, "next_cursor": cursor, "provenance": provenance}


class Pages:
    def __init__(self, *pages):
        self.pages, self.calls = list(pages), []

    def __call__(self, tool, arguments):
        self.calls.append((tool, dict(arguments)))
        return self.pages.pop(0)


def rule(n):
    return Rule(f"r{n}", 1, f"규칙{n}", f"목적{n}", "pk", 3)


class Ask:
    def __init__(self, *answers):
        self.answers, self.prompts = list(answers), []

    def __call__(self, system, text):
        self.prompts.append((system, text))
        item = self.answers.pop(0)
        return item if item is None or isinstance(item, str) else json.dumps(item, ensure_ascii=False)


class ListTests(unittest.TestCase):
    def test_lists_every_page(self):
        call = Pages(page([row(1), row(2)], "c1"), page([row(3)]))
        self.assertEqual([item.ruleset_id for item in list_rules(call)], ["r1", "r2", "r3"])
        self.assertEqual(call.calls[1], ("ruleset_list", {"limit": 20, "cursor": "c1"}))

    def test_repeated_cursor_fails(self):
        with self.assertRaises(ValueError):
            list_rules(Pages(page([row(1)], "c1"), page([row(2)], "c1")))

    def test_201_rules_fail(self):
        def pages(total):
            return Pages(*(page([row(n) for n in range(at, min(at + 20, total))], f"c{at}" if at + 20 < total else None) for at in range(0, total, 20)))

        self.assertEqual(len(list_rules(pages(200))), 200)
        with self.assertRaises(McpError) as caught:
            list_rules(pages(201))
        self.assertEqual(caught.exception.code, "LIMIT_EXCEEDED")

    def test_list_changed_between_pages_is_stale(self):
        for code in ("CURSOR_INVALID", "MCP_RPC_ERROR"):
            def call(tool, arguments, code=code):
                if "cursor" in arguments:
                    raise McpError(code)
                return page([row(1)], "c1")
            with self.assertRaises(Stale):
                list_rules(call)

    def test_too_many_short_pages_fail_instead_of_choosing_from_a_part(self):
        with self.assertRaises(McpError):
            list_rules(Pages(*(page([row(n)], f"c{n}") for n in range(30))))

    def test_unapproved_list_fails(self):
        for bad in (page([row(1)], provenance="DRAFT"), page([row(1, published=False)]), page([row(1, name="")]), page(None), page([row(1, revision="1")])):
            with self.assertRaises(ValueError):
                list_rules(Pages(bad))


class PickTests(unittest.TestCase):
    RULES = [rule(n) for n in range(1, 5)]

    def test_picks_one_or_two(self):
        for ids in (["R1"], ["R1", "R2"]):
            picked = pick_rules(self.RULES, "질문", Ask({"sure": True, "rules": ids}))
            self.assertEqual((picked.kind, [f"R{item.ruleset_id[1:]}" for item in picked.rules]), ("chosen", ids))

    def test_three_or_unsure_is_ambiguous(self):
        for answer in ({"sure": True, "rules": ["R1", "R2", "R3"]}, {"sure": False, "rules": ["R1"]}, {"sure": False, "rules": []}):
            self.assertEqual(pick_rules(self.RULES, "질문", Ask(answer)).kind, "ambiguous")

    def test_sure_empty_is_none(self):
        self.assertEqual(pick_rules(self.RULES, "질문", Ask({"sure": True, "rules": []})).kind, "none")
        self.assertEqual(pick_rules([], "질문", Ask()).kind, "none")

    def test_unreadable_pick_fails(self):
        for answer in (None, "모르겠습니다", {"sure": True, "rules": ["R9"]}, {"rules": ["R1"]}, {"sure": True}):
            with self.assertRaises(ValueError):
                pick_rules(self.RULES, "질문", Ask(answer, answer))

    def test_prompt_has_names_and_purposes_only(self):
        ask = Ask({"sure": True, "rules": ["R1"]})
        pick_rules([Rule("secret-id", 1, "이름", "목적", "pack-id", 3)], "물음", ask)
        text = ask.prompts[0][1]
        self.assertIn("R1: 이름 — 목적", text)
        self.assertNotIn("secret-id", text)
        self.assertNotIn("pack-id", text)

    def test_prompt_does_not_push_toward_one_rule(self):
        # A05(2026-12-05 화면): 「하나 먼저」 문구를 넣은 뒤 정답 규칙을 빼고 옆 규칙 하나만 고르는 일이 6회 중 3회 생겼다(넣기 전 3회 중 0회).
        # 옆 규칙까지 고른 경우는 판정 쪽 좁히기(question_answerability._set_aside)가 안전하게 처리하므로 문구를 되돌렸다.
        ask = Ask({"sure": True, "rules": ["R1"]})
        pick_rules(self.RULES, "질문", ask)
        system = ask.prompts[0][0]
        self.assertNotIn("Prefer one rule", system)
        self.assertNotIn("주차 요금표 개정 시 고지 방법", system)
        self.assertIn("choose at most two that the question directly asks about", system)

    def test_prompt_rejects_rule_that_shares_only_the_event_word(self):
        # 2026-12-07 화면(30절): 「청약을 철회할 수 있는 기간」 질문에 「주계약 … 철회 시 특약 소멸」을 골라 관련 없는 조건을 되물었다.
        # 같은 사건 말(해지·철회)을 써도 규칙이 정하는 것(그 뒤 결과)과 질문이 묻는 것(기한)이 다르면 고르지 않게 한다. 예시는 주차 말만 쓴다.
        ask = Ask({"sure": True, "rules": []})
        pick_rules(self.RULES, "질문", ask)
        system = ask.prompts[0][0]
        self.assertIn("what it decides is what the question asks for", system)
        self.assertIn('"정기권 해지 시 주차 등록 말소"', system)
        self.assertIn('"정기권은 언제까지 해지할 수 있나요?"', system)
        # 검토 지적: 「~시 …」 규칙을 통째로 빼지 않도록 같은 규칙을 고르는 짝 예시도 둔다.
        self.assertIn("a question about what the rule decides still matches", system)
        self.assertIn('"정기권을 해지하면 주차 등록은 어떻게 되나요?" gives that rule', system)
        for word in ("청약", "철회", "특약", "주계약"):
            self.assertNotIn(word, system)


def cond(label, datatype="boolean", value=True, key="k1", operator="EQUALS"):
    return Condition(key, label, ({"subject": key, "datatype": datatype, "operator": operator, "value": value},))


def said(value, quote):
    return {"status": "said", "value": value, "quote": quote}


# 「예」로 받아야 하는 시험에 쓰는 규칙의 글(실제로는 고른 규칙의 이름·목적이 들어간다).
RULES = ("시설 예약 규칙: 예약한 사람은 시설을 쓸 수 있고 회비를 내야 한다. 대여 규칙: 늦게 반납한 사람도 또 빌릴 수 있는지. "
         "앰프를 쓰고 공연하면 신고한다. 요금을 미납하면 이용이 막힌다. 흡연 벌금. 결혼·출산 휴가. 주차 요금. 헬멧을 쓰면 탈 수 있다. "
         "계약 연장 시 조건이 바뀐다. 전입 신고 지원금. 휴학 등록금. 퇴사 시 장비를 돌려줘야 하고 실업급여를 받는다. 여행자 보험 출장비. "
         "해외 연수 일수 수당. 안전 교육을 이수하면 들어갈 수 있다. 반려동물 등록 할인. 통근 버스 교통비. 야근 식비.")


def one(message, condition, answer, rule_text=RULES):
    return read_facts([condition], message, Ask(answer), rule_text=rule_text)


class InventedFactTests(unittest.TestCase):
    """말하지 않은 사실은 하나도 남지 않아야 한다."""

    def none(self, message, condition, answer):
        got = one(message, condition, answer)
        self.assertEqual(got.facts, {}, got.results)
        self.assertNotIn("used", got.results.values())

    def test_quote_must_be_written(self):
        self.none("회의실을 쓰나요?", cond("예약 여부"), said(True, "예약했으면"))

    def test_asked_part_is_not_a_fact(self):
        self.none("예약을 했나요?", cond("예약 여부"), said(True, "예약을 했나요"))
        self.none("30일을 넘나요?", cond("대여 일수", "integer", 30), said(30, "30일을 넘나요"))

    def test_denied_is_not_true(self):
        self.none("예약을 안 했으면 쓸 수 있나요?", cond("예약 여부"), said(True, "예약을 안 했으면"))
        self.none("예약을 안 했으면 쓸 수 있나요?", cond("예약 여부"), said("예", "예약을 안 했으면"))

    def test_false_needs_denial(self):
        self.none("예약했으면 쓸 수 있나요?", cond("예약 여부"), said(False, "예약했으면"))

    def test_other_unit_number(self):
        self.none("3개월 빌리면 되나요?", cond("대여 일수", "integer", 3), said(3, "3개월"))

    def test_outcome_is_not_a_fact(self):
        self.none("늦으면 불이익이 있나요?", cond("불이익"), said(True, "늦으면"))

    def test_asked_only_is_not_a_fact(self):
        asked = {"status": "asked_only"}  # 예/아니오의 「묻기만 함」은 한 번 더 묻는다(SecondReadingTests).
        got = read_facts([cond("무효 사유 여부")], "무효 사유가 되나요?", Ask(asked, asked), rule_text=RULES)
        self.assertEqual((got.facts, got.results["k1"]), ({}, "asked_only"))

    def test_not_said_is_not_a_fact(self):
        self.none("회의실을 쓰나요?", cond("예약 여부"), {"status": "not_said", "value": True, "quote": "회의실을"})

    def test_short_quote_does_not_hide_a_denial(self):
        for message, quote in (("예약을 안 했으면 쓸 수 있나요?", "했으면"), ("예약하지 않았으면 쓸 수 있나요?", "예약"), ("예약을 하지 않은 경우에 쓸 수 있나요?", "예약을")):
            self.none(message, cond("예약 여부"), said(True, quote))

    def test_short_quote_does_not_hide_the_asked_part(self):
        for message, quote in (("예약을 했나요?", "예약을 했"), ("예약을 했나요?", "예약"), ("예약을 했는지 알려 주세요.", "예약을 했는지"), ("늦게 오면 예약이 취소되나요?", "예약이"), ("제한 되나요?", "제한"),
                               ("30일을 넘나요?", "30일")):
            self.none(message, cond("예약 여부"), said(True, quote))
        self.none("30일을 넘나요?", cond("대여 일수", "integer", 30), said(30, "30일"))

    def test_part_of_a_number_or_another_unit_is_not_the_number(self):
        for message, label, value, quote in (("13일 빌리면 되나요?", "대여 일수", 3, "3일 빌리면"), ("3개월 전에 5일 빌렸으면 되나요?", "대여 일수", 3, "3개월 전에 5일 빌렸으면"),
                                             ("5만원 냈으면 되나요?", "납부 금액", 5, "5만원 냈으면"), ("자전거 4대를 빌리면 되나요?", "대여 일수", 4, "4대를 빌리면"),
                                             ("2일 지났으면 되나요?", "경과시간", 2, "2일 지났으면"), ("1,200원 냈으면 되나요?", "납부 금액", 200, "200원 냈으면")):
            self.none(message, cond(label, "integer", 1), said(value, quote))

    def test_words_that_only_look_like_a_denial(self):
        self.none("미리 예약했으면 쓸 수 있나요?", cond("예약 여부"), said(False, "미리 예약했으면"))
        self.none("예약했지만 회비를 안 냈으면 되나요?", cond("예약 여부"), said(False, "예약했지만 회비를 안 냈으면"))
        self.none("미팅에 참석하지 않았으면 되나요?", cond("미팅 참석 여부"), said(True, "미팅에 참석하지 않았으면"))
        self.none("그동안 예약했으면 되나요?", cond("예약 여부"), said(False, "그동안 예약했으면"))

    def test_huge_number_is_dropped(self):
        self.none("2명이면 되나요?", cond("인원", "integer", 2), said(10 ** 400, "2명이면"))


class FactTests(unittest.TestCase):
    def test_words_that_only_look_like_a_denial_do_not_block(self):
        self.assertEqual(one("미리 예약했으면 쓸 수 있나요?", cond("예약 여부"), said(True, "미리 예약했으면")).facts, {"k1": True})
        self.assertEqual(one("예약했지만 회비를 안 냈으면 되나요?", cond("예약 여부"), said(True, "예약했지만")).facts, {})

    def test_money_in_ten_thousands(self):
        self.assertEqual(one("5만원 납부했으면 되나요?", cond("납부 금액", "integer", 1), said(50000, "5만원 납부했으면")).facts, {"k1": 50000})

    def test_stated_part_of_the_asking_clause(self):
        self.assertEqual(one("늦게 반납한 사람도 또 빌릴 수 있나요?", cond("지연 반납 여부"), said(True, "늦게 반납한")).facts, {"k1": True})
        self.assertEqual(one("인원 3명까지 같이 쓸 수 있나요?", cond("인원", "integer", 2), said(3, "인원 3명까지")).facts, {"k1": 3})

    def test_true_forms_are_the_same(self):
        for value in (True, "true", "예", "네"):
            self.assertEqual(one("예약했으면 쓸 수 있나요?", cond("예약 여부"), said(value, "예약했으면")).facts, {"k1": True})

    def test_false_forms_are_the_same(self):
        for value in (False, "false", "아니오"):
            self.assertEqual(one("예약을 안 했으면 쓸 수 있나요?", cond("예약 여부"), said(value, "예약을 안 했으면")).facts, {"k1": False})

    def test_words_that_differ_from_the_label_are_asked_again(self):
        got = one("비번을 새로 정했으면 알려야 하나요?", cond("비밀번호 변경 여부"), said("예", "비번을 새로 정했으면"))
        self.assertEqual((got.facts, got.results["k1"]), ({}, "name_not_said"))

    def test_condition_part_before_the_asked_part_counts(self):
        self.assertEqual(one("비밀번호를 변경했으면 알려야 하나요?", cond("비밀번호 변경 여부"), said(True, "비밀번호를 변경했으면 알려야 하나요?")).facts, {"k1": True})

    def test_denial_inside_the_label_may_be_true(self):
        self.assertEqual(one("요금을 미납했으면 막히나요?", cond("요금 미납 여부"), said(True, "요금을 미납했으면")).facts, {"k1": True})

    def test_same_number_goes_to_one_condition(self):
        two = [cond("배차당 경과 사용일수", "integer", 90, "a"), cond("경과일수", "integer", 30, "b")]
        ask = Ask(said(100, "배차당 경과 100일을 쓰면"), said(100, "100일"), {"owner": "F1"})
        got = read_facts(two, "한 번 배차당 경과 100일을 쓰면 되나요?", ask)
        self.assertEqual(got.facts, {"a": 100})
        self.assertEqual(got.results["b"], "number_of_other_condition")
        self.assertEqual(len(ask.prompts), 3)

    def test_unknown_number_owner_drops_both(self):
        two = [cond("배차당 경과 사용일수", "integer", 90, "a"), cond("경과일수", "integer", 30, "b")]
        for owner in ("unknown", "F9"):
            self.assertEqual(read_facts(two, "경과 100일을 쓰면 되나요?", Ask(said(100, "100일"), said(100, "100일"), {"owner": owner})).facts, {})

    def test_two_numbers_do_not_collide(self):
        two = [cond("인원", "integer", 2, "a"), cond("연습 시간", "integer", 2, "b")]
        ask = Ask(said(2, "2명이"), said(2, "2시간 쓰면"))
        self.assertEqual(read_facts(two, "인원 2명이 연습 2시간 쓰면 되나요?", ask).facts, {"a": 2, "b": 2})

    def test_repeated_quote_collides(self):
        two = [cond("빌린 일수", "integer", 2, "a"), cond("늦은 일수", "integer", 2, "b")]
        ask = Ask(said(2, "2일"), said(2, "늦게 2일"), {"owner": "unknown"})
        self.assertEqual(read_facts(two, "2일 빌려 늦게 2일 뒤 내면 되나요?", ask).facts, {})

    def test_korean_count_position(self):
        two = [cond("인원", "integer", 2, "a"), cond("대여 횟수", "integer", 2, "b")]
        ask = Ask(said(2, "두 명이"), said(2, "두 번 대여하면"))
        self.assertEqual(read_facts(two, "인원 두 명이 두 번 대여하면 되나요?", ask).facts, {"a": 2, "b": 2})

    def test_unnamed_condition_is_not_asked(self):
        ask = Ask()
        got = read_facts([Condition("k", None, ({"subject": "k", "datatype": "boolean", "operator": "EQUALS", "value": True},))], "예약했으면?", ask)
        self.assertEqual((got.facts, got.results["k"], ask.prompts), ({}, "no_name", []))

    def test_same_name_keeps_keys_apart(self):
        two = [cond("인원", "integer", 2, "a"), cond("인원", "integer", 3, "b")]
        got = read_facts(two, "인원 2명이 쓰나요, 3명이 쓰면 되나요?", Ask(said(2, "2명이"), {"status": "not_said"}))
        self.assertEqual(got.facts, {"a": 2})

    def test_ask_failure_fails(self):
        for bad in (None, "모름", {"status": "maybe"}, {"answer": ""}):
            with self.assertRaises(ValueError):
                # 첫 조건 이름이 메시지에 없어야 「말하지 않음」을 다시 묻지 않는다(A09 다시 묻기).
                read_facts([cond("결제 여부", key="a"), cond("등록 여부", key="b")], "예약했으면 되나요?", Ask({"status": "not_said"}, bad, bad))

    def test_wrong_kind_is_dropped(self):
        got = one("경차면 되나요?", cond("차종", "string", "승합차"), said("경차", "경차면"))
        self.assertEqual((got.facts, got.results["k1"]), ({}, "wrong_kind"))
        self.assertEqual(one("경차면 되나요?", cond("등록 여부"), said("경차", "경차면")).facts, {})

    def test_number_given_as_text(self):
        self.assertEqual(one("인원 2명이면 되나요?", cond("인원", "integer", 2), said("2명", "인원 2명이면")).facts, {"k1": 2})

    def test_text_numbers_also_collide(self):
        two = [cond("경과 사용일수", "integer", 90, "a"), cond("경과일수", "integer", 30, "b")]
        self.assertEqual(read_facts(two, "경과 100일을 쓰면 되나요?", Ask(said("100일", "100일"), said(100, "100일"), {"owner": "F1"})).facts, {"a": 100})

    def test_one_condition_per_call(self):
        ask = Ask({"status": "not_said"}, {"status": "not_said"})
        read_facts([cond("예약 여부", key="a"), cond("인원", "integer", 2, "b")], "질문인가요?", ask)
        self.assertIn("예약 여부 (예/아니오)", ask.prompts[0][1])
        self.assertNotIn("인원", ask.prompts[0][1])
        self.assertIn("인원 (숫자)", ask.prompts[1][1])
        self.assertNotIn("예약", ask.prompts[1][1])

    def test_results_hold_no_value_or_quote(self):
        got = one("비밀번호를 변경했으면 알려야 하나요?", cond("비밀번호 변경 여부"), said(True, "비밀번호를 변경했으면"))
        self.assertEqual(got.results, {"k1": "used"})


class StrictNumberTests(unittest.TestCase):
    """숫자는 단위가 조건과 정확히 맞거나 조건 이름의 낱말이 바로 옆에 있을 때만 쓴다."""

    def test_dropped(self):
        for message, label, value, quote in (
            ("회원 15명이 온실에 가면 허가가 필요한가요?", "반입 화분 수", 15, "회원 15명이 온실에 가면"),
            ("회원 15명이 화분을 들이면 허가가 필요한가요?", "반입 화분 수", 15, "회원 15명이 화분을 들이면"),
            ("화분을 15명이 들이면 허가가 필요한가요?", "반입 화분 수", 15, "화분을 15명이 들이면"),
            ("상자 15개를 들이면 허가가 필요한가요?", "반입 화분 수", 15, "상자 15개를 들이면"),
            ("강아지 5마리를 데려오면 되나요?", "대여 일수", 5, "5마리를 데려오면"),
            ("대여 5마리를 하면 되나요?", "대여 일수", 5, "대여 5마리를 하면"),
            ("5를 빌리면 되나요?", "대여 일수", 5, "5를 빌리면"),
            ("3일 전에 예약했으면 되나요?", "대여 일수", 3, "3일 전에 예약했으면"),
            ("30이면 문을 닫나요?", "실내 온도", 30, "30이면"),
            ("강좌가 5회인데 지각하면 빠지나요?", "지각 횟수", 5, "강좌가 5회인데 지각하면"),
            ("친구 12명이 가면 할인되나요?", "이용 인원", 12, "친구 12명이 가면"),
            ("5일 빌리면 되나요?", "대여 일수", 5, "5일 빌리면"),
            ("텐트를 5일 안에 돌려주면 되나요?", "텐트 사용 일수", 5, "텐트를 5일 안에 돌려주면"),
            ("텐트를 5일마다 닦으면 되나요?", "텐트 사용 일수", 5, "텐트를 5일마다 닦으면"),
        ):
            self.assertEqual(one(message, cond(label, "integer", 1), said(value, quote)).facts, {}, message)

    def test_kept(self):
        for message, label, value, quote in (
            ("화분 12개를 들이면 되나요?", "반입 화분 수", 12, "화분 12개를 들이면"),
            ("화분을 12개 들이면 되나요?", "반입 화분 수", 12, "화분을 12개 들이면"),
            ("12개의 화분을 들이면 되나요?", "반입 화분 수", 12, "12개의 화분을 들이면"),
            ("참석자 15명이 오면 되나요?", "참석자 수", 15, "참석자 15명이 오면"),
            ("대여 5일이면 되나요?", "대여 일수", 5, "대여 5일이면"),
            ("네 번 지각했으면 빠지나요?", "지각 횟수", 4, "네 번 지각했으면"),
            ("대여 일수가 5이면 되나요?", "대여 일수", 5, "대여 일수가 5이면"),
            ("실내 온도가 30도면 문을 닫나요?", "실내 온도", 30, "실내 온도가 30도면"),
            ("고장 후 경과 3일이면 되나요?", "고장 후 경과일수", 3, "경과 3일이면"),
        ):
            self.assertEqual(one(message, cond(label, "integer", 1), said(value, quote)).facts, {"k1": value}, message)

    def reply(self, replies, label="반입 화분 수", value=12, quote="12개예요", asked="온실에 화분을 들이면 되나요?"):
        message = "\n".join([asked, *(text for _, text in replies)])
        return read_facts([cond(label, "integer", 1)], message, Ask(said(value, quote)), replies).facts

    def test_reply_to_the_only_requested_fact(self):
        self.assertEqual(self.reply([(("반입 화분 수",), "12개예요.")]), {"k1": 12})
        self.assertEqual(self.reply([(("반입 화분 수",), "12개예요."), (("허가 여부",), "네")]), {"k1": 12})
        self.assertEqual(self.reply([(("반입 화분 수",), "12예요")], quote="12예요"), {"k1": 12})

    def test_reply_must_be_only_the_number(self):
        for reply, quote in (("수업은 12개이고 화분은 아직 안 정했어요.", "수업은 12개"), ("상자가 12개예요.", "상자가 12개"), ("12개는 아니에요.", "12개"), ("12개 말고요.", "12개"),
                             ("12개 맞나요?", "12개"), ("모르겠어요. 12개예요? 상자는요.", "12개"), ("12개쯤 될까요?", "12개")):
            self.assertEqual(self.reply([(("반입 화분 수",), reply)], quote=quote), {}, reply)
        for reply, quote in (("12개", "12개"), ("12개요.", "12개요"), ("12개입니다", "12개입니다"), ("네, 12개예요.", "12개예요"), ("반입 화분 수는 12개예요.", "반입 화분 수는 12개"), ("총 12개예요", "12개예요")):
            self.assertEqual(self.reply([(("반입 화분 수",), reply)], quote=quote), {"k1": 12}, reply)

    def test_people_unit_is_only_for_people(self):
        for label in ("대여 의자 수", "보관 상자 수", "관리 공원 수", "사고 발생 수", "서류 확인 수"):
            self.assertEqual(self.reply([((label,), "12명이에요")], label=label, quote="12명이에요"), {}, label)
        for label in ("참석자 수", "직원 수", "수강생 수", "방문객 수"):
            self.assertEqual(self.reply([((label,), "12명이에요")], label=label, quote="12명이에요"), {"k1": 12}, label)

    def test_reply_that_is_not_clear_is_dropped(self):
        self.assertEqual(self.reply([(("반입 화분 수", "대여 일수"), "12개예요.")]), {})
        self.assertEqual(self.reply([(("상자 수",), "12개예요.")]), {})
        self.assertEqual(self.reply([(("반입 화분 수",), "12명이에요")], quote="12명이에요"), {})
        self.assertEqual(self.reply([(("반입 화분 수",), "상자 12개, 화분은 3개예요")], quote="상자 12개"), {})
        self.assertEqual(self.reply([(("반입 화분 수",), "모르겠어요")], quote="상자 12개", asked="상자 12개를 들이면 되나요?"), {})


class MissedTests(unittest.TestCase):
    def test_name_ending_in_a_general_word(self):
        for message, label, value, quote in (("썰매 이용 시간이 5시간이면 되나요?", "썰매 이용 시간", 5, "썰매 이용 시간이 5시간이면"), ("체납 금액이 80000원이면 되나요?", "체납 금액", 80000, "체납 금액이 80000원이면")):
            self.assertEqual(one(message, cond(label, "integer", 1), said(value, quote)).facts, {"k1": value}, message)

    def test_general_words_alone_are_not_the_name(self):
        for message, value, quote in (("버스 이용 시간이 5시간이면 되나요?", 5, "버스 이용 시간이 5시간이면"), ("버스 이용이 5시간이면 되나요?", 5, "버스 이용이 5시간이면"), ("회의 시간이 5시간이면 되나요?", 5, "회의 시간이 5시간이면")):
            self.assertEqual(one(message, cond("썰매 이용 시간", "integer", 1), said(value, quote)).facts, {}, message)

    def test_unreadable_answer_is_asked_once_more(self):
        ask = Ask("{broken", {"sure": True, "rules": []})
        self.assertEqual((pick_rules([rule(1)], "질문", ask).kind, len(ask.prompts)), ("none", 2))
        with self.assertRaises(ValueError):
            pick_rules([rule(1)], "질문", Ask("{broken", "{broken"))
        ask = Ask("{broken", said(True, "예약했으면"))
        self.assertEqual(read_facts([cond("예약 여부")], "예약했으면 되나요?", ask).facts, {"k1": True})

    def test_quote_with_another_ending(self):
        yes = cond("앰프 사용 여부")
        self.assertEqual(one("앰프를 쓰고 공연하면 신고하나요?", yes, said(True, "앰프를 쓰면")).facts, {"k1": True})
        for message, quote in (("앰프를 쓰나요?", "앰프를 쓰면"), ("앰프를 쓰지 않으면 신고하나요?", "앰프를 쓰면"), ("앰프를 사면 되나요?", "앰프를 쓰면"), ("앰프 규정이 바뀌면 되나요?", "앰프를 쓰면")):
            self.assertEqual(one(message, yes, said(True, quote)).facts, {}, message)

    def test_part_of_another_word_is_not_the_name(self):
        for message, label, value, quote in (("조리실이 10시간 여는데 되나요?", "조리 시간", 10, "조리실이 10시간 여는데"), ("화분대 12개를 들이면 되나요?", "반입 화분 수", 12, "화분대 12개를 들이면"),
                                             ("지각비가 5회분이면 되나요?", "지각 횟수", 5, "지각비가 5회분이면"), ("12개의 화분대를 들이면 되나요?", "반입 화분 수", 12, "12개의 화분대를 들이면")):
            self.assertEqual(one(message, cond(label, "integer", 1), said(value, quote)).facts, {}, message)
        for message, label, value, quote in (("조리를 3시간 하면 되나요?", "조리 시간", 3, "조리를 3시간 하면"), ("세 번 지각했으면 되나요?", "지각 횟수", 3, "세 번 지각했으면"), ("세 번 지각한 사람도 되나요?", "지각 횟수", 3, "세 번 지각한")):
            self.assertEqual(one(message, cond(label, "integer", 1), said(value, quote)).facts, {"k1": value}, message)

    def test_name_alone_is_not_yes(self):
        for message, label, quote in (("앰프 규정이 바뀌면 되나요?", "앰프 사용 여부", "앰프"), ("앰프를 새로 사면 되나요?", "앰프 사용 여부", "앰프를"), ("예약 규정이 바뀌면 되나요?", "예약 여부", "예약")):
            self.assertEqual(one(message, cond(label), said(True, quote)).facts, {}, message)
        for message, label, quote in (("예약했으면 되나요?", "예약 여부", "예약했으면"), ("미성년 회원이면 되나요?", "미성년 회원 여부", "미성년 회원이면")):
            self.assertEqual(one(message, cond(label), said(True, quote)).facts, {"k1": True}, message)

    def test_yes_needs_a_word_of_the_name(self):
        for message, label, quote in (("용접하면 되나요?", "불꽃 발생 여부", "용접하면"), ("조리하면 되나요?", "가스 사용 여부", "조리하면"), ("용접하면 되나요?\n3시간이에요.", "불꽃 발생 여부", "3시간이에요."),
                                      ("버스를 사용하면 되나요?", "가스 사용 여부", "버스를 사용하면")):
            self.assertEqual(one(message, cond(label), said(True, quote)).facts, {}, message)
        for message, label, quote in (("불꽃이 튀면 되나요?", "불꽃 발생 여부", "불꽃이 튀면"), ("주소를 바꿨으면 되나요?", "주소변경여부", "주소를 바꿨으면")):
            self.assertEqual(one(message, cond(label), said(True, quote)).facts, {"k1": True}, message)

    def test_viewers_are_people(self):
        self.assertEqual(one("야간 관람객이 45명이면 되나요?", cond("야간 관람객 수", "integer", 1), said(45, "야간 관람객이 45명이면")).facts, {"k1": 45})

    def test_readable_but_wrong_answer_is_not_asked_again(self):
        ask = Ask({"sure": True, "rules": ["R9"]})
        with self.assertRaises(ValueError):
            pick_rules([rule(1)], "질문", ask)
        self.assertEqual(len(ask.prompts), 1)


class ReviewTests(unittest.TestCase):
    def test_word_endings_that_are_not_doing(self):
        for message, label, value, quote in (("직원한테 3번 전화했어요. 되나요?", "직원 수", 3, "직원한테 3번 전화했어요"), ("회원인증 3회 실패했어요. 되나요?", "회원 수", 3, "회원인증 3회 실패했어요"),
                                             ("회원이고 3회 방문했어요. 되나요?", "회원 수", 3, "회원이고 3회 방문했어요")):
            self.assertEqual(one(message, cond(label, "integer", 1), said(value, quote)).facts, {}, message)
        self.assertEqual(one("세 번 지각했으면 되나요?", cond("지각 횟수", "integer", 1), said(3, "세 번 지각했으면")).facts, {"k1": 3})

    def test_only_the_last_reply_to_the_same_question_counts(self):
        replies = [(("주차 시간",), "3시간"), (("주차 시간",), "5시간이요")]
        message = "주차 요금이 얼마인가요?\n3시간\n5시간이요"
        self.assertEqual(read_facts([cond("주차 시간", "integer", 1)], message, Ask(said(3, "3시간")), replies).facts, {})
        self.assertEqual(read_facts([cond("주차 시간", "integer", 1)], message, Ask(said(5, "5시간이요")), replies).facts, {"k1": 5})

    def test_denied_number_is_dropped(self):
        self.assertEqual(one("가족 3명 말고 혼자 가면 되나요?", cond("가족 수", "integer", 1), said(3, "가족 3명 말고 혼자 가면")).facts, {})
        self.assertEqual(one("회비를 안 내서 미납 3회이면 되나요?", cond("회비 미납 횟수", "integer", 1), said(3, "회비를 안 내서 미납 3회이면")).facts, {"k1": 3})


class TopicOnlyTests(unittest.TestCase):
    """주제만 꺼낸 말은 그렇다고 말한 것이 아니다."""

    def test_topic_only_is_not_yes(self):
        for message, label, quote in (
            ("회원 가입 방법 알려 주세요. 할인되나요?", "회원 가입 여부", "회원 가입"),
            ("흡연 구역 위치 알려 주세요. 벌금이 있나요?", "흡연 여부", "흡연 구역"),
            ("결혼한 친구가 물어봐요. 휴가가 나오나요?", "결혼 여부", "결혼한 친구가"),
            ("결혼 준비 중이에요. 휴가가 나오나요?", "결혼 여부", "결혼 준비 중이에요"),
            ("결혼식장 예약을 했어요. 휴가가 나오나요?", "결혼 여부", "결혼식장 예약을 했어요"),
            ("가입하려다 그만뒀어요. 할인되나요?", "가입 여부", "가입하려다 그만뒀어요"),
            ("가입을 하려고 하면 할인되나요?", "가입 여부", "가입을 하려고 하면"),
            ("주차 대신 버스를 탔어요. 요금이 있나요?", "주차 여부", "주차 대신 버스를 탔어요"),
            ("가입 예정이면 할인되나요?", "가입 여부", "가입 예정이면"),
            ("동생이 흡연했으면 벌금이 있나요?", "흡연 여부", "동생이 흡연했으면"),
            ("계약 연장 방법이 궁금해요. 바뀌나요?", "계약 연장 여부", "계약 연장 방법이"),
            ("계약 연장 서류를 보면 되나요?", "계약 연장 여부", "계약 연장 서류를 보면"),
        ):
            self.assertEqual(one(message, cond(label), said(True, quote)).facts, {}, message)

    def test_review_two(self):
        for message, label in (
            ("가입 거절됐어요. 되나요?", "가입 여부"), ("가입 실패했어요. 되나요?", "가입 여부"), ("예약 취소했어요. 되나요?", "예약 여부"), ("예약 마감됐어요. 되나요?", "예약 여부"),
            ("대출 거절당했어요. 되나요?", "대출 여부"), ("흡연 금지예요. 되나요?", "흡연 여부"), ("흡연 단속했어요. 되나요?", "흡연 여부"), ("결혼 축하해요. 되나요?", "결혼 여부"),
            ("결혼 반대했어요. 되나요?", "결혼 여부"), ("등록 마감이에요. 되나요?", "등록 여부"), ("계약 해지했어요. 되나요?", "계약 연장 여부"), ("주소 확인했어요. 되나요?", "주소변경 여부"),
            ("결혼할 거예요. 되나요?", "결혼 여부"), ("다음 달에 결혼해요. 되나요?", "결혼 여부"), ("내년에 가입할 거예요. 되나요?", "가입 여부"),
            ("친구가 지난 주말에 결혼했어요. 되나요?", "결혼 여부"), ("사촌이 결혼했어요. 되나요?", "결혼 여부"), ("회사 선배가 결혼했어요. 되나요?", "결혼 여부"),
            ("제 동생분이 결혼했어요. 되나요?", "결혼 여부"), ("결혼했어요? 되나요?", "결혼 여부"), ("결혼해요? 되나요?", "결혼 여부"),
        ):
            quote = message.split(" 되나요?")[0]
            self.assertEqual(one(message, cond(label), said(True, quote)).facts, {}, message)
        for message, label, quote in (("주소를 변경했으면 되나요?", "주소변경 여부", "주소를 변경했으면"), ("자격증이 있으면 되나요?", "자격증 보유 여부", "자격증이 있으면"),
                                      ("건강 검진을 받았으면 되나요?", "건강 검진 수검 여부", "건강 검진을 받았으면"), ("결혼했으면 되나요?", "결혼 여부", "결혼했으면")):
            self.assertEqual(one(message, cond(label), said(True, quote)).facts, {"k1": True}, message)

    def test_said_is_still_yes(self):
        for message, label, quote in (
            ("회원 가입을 했으면 할인되나요?", "회원 가입 여부", "회원 가입을 했으면"),
            ("흡연했으면 벌금이 있나요?", "흡연 여부", "흡연했으면"),
            ("결혼했으면 휴가가 나오나요?", "결혼 여부", "결혼했으면"),
            ("주차를 이미 했으면 요금이 있나요?", "주차 여부", "주차를 이미 했으면"),
            ("요금을 미납했으면 막히나요?", "요금 미납 여부", "요금을 미납했으면"),
            ("늦게 반납한 사람도 또 빌릴 수 있나요?", "지연 반납 여부", "늦게 반납한"),
            ("미성년 회원이면 되나요?", "미성년 회원 여부", "미성년 회원이면"),
            ("헬멧을 썼으면 탈 수 있나요?", "헬멧 착용 여부", "헬멧을 썼으면"),
            ("계약을 연장했으면 바뀌나요?", "계약 연장 여부", "계약을 연장했으면"),
            ("배우자가 출산했으면 휴가가 나오나요?", "배우자 출산 여부", "배우자가 출산했으면"),
            ("안전 교육을 이수했고 들어가면 되나요?", "안전 교육 이수 여부", "안전 교육을 이수했고"),
            ("식비가 나오나요?\n네, 야근했어요.", "야근 여부", "야근했어요"),
        ):
            self.assertEqual(one(message, cond(label), said(True, quote)).facts, {"k1": True}, message)


class FrameTests(unittest.TestCase):
    """「예」는 그 문장 전체가 「(저는) + 조건 이름 + 했어요/했으면/하면」 틀에 맞을 때만 받는다."""

    def test_review_three_is_not_yes(self):
        for message, label in (
            ("결혼하고 싶어요. 되나요?", "결혼 여부"), ("가입하고 싶은데 할인되나요?", "가입 여부"), ("흡연하고 싶을 때 되나요?", "흡연 여부"),
            ("결혼했으면 좋겠어요.", "결혼 여부"), ("자격증 있었으면 좋겠어요.", "자격증 보유 여부"), ("퇴사했으면 했지만 아직이에요.", "퇴사 여부"), ("결혼하고 말겠어요.", "결혼 여부"),
            ("그 사람이 퇴사했어요.", "퇴사 여부"), ("걔가 퇴사했어요.", "퇴사 여부"), ("팀장이 퇴사했어요.", "퇴사 여부"), ("김대리가 퇴사했어요.", "퇴사 여부"),
            ("남자친구가 퇴사했어요.", "퇴사 여부"), ("와이프가 퇴사했어요.", "퇴사 여부"), ("회사 사람들이 퇴사했어요.", "퇴사 여부"), ("다들 퇴사했어요.", "퇴사 여부"),
            ("아이가 가입했어요.", "가입 여부"), ("우리 애가 가입했어요.", "가입 여부"), ("누가 가입했어요.", "가입 여부"), ("회사가 가입했어요.", "가입 여부"),
            ("배우자 회사 동기가 출산했어요.", "배우자 출산 여부"), ("흡연하고 계신 분 계세요.", "흡연 여부"),
            ("퇴사한 사람 있는데 되나요?", "퇴사 여부"), ("퇴사한 사람만 된대요.", "퇴사 여부"), ("규정에 퇴사한 자는 제외라고 돼 있어요.", "퇴사 여부"),
            ("퇴사한 동기가 있는데 되나요?", "퇴사 여부"), ("퇴사했던 회사에서 연락 왔어요.", "퇴사 여부"), ("퇴사한 회사 동료예요.", "퇴사 여부"), ("가입한 사람한테만 준대요.", "가입 여부"),
            ("자격증 시험 있어요.", "자격증 보유 여부"), ("자격증 학원 있어요.", "자격증 보유 여부"), ("자격증 따는 사람 있어요.", "자격증 보유 여부"),
            ("교육 신청 마쳤어요.", "교육 이수 여부"), ("안전 교육 예약 마쳤어요.", "안전 교육 이수 여부"), ("건강 검진 안내문 받았어요.", "건강 검진 수검 여부"),
            ("헬멧 끼워 팔아요.", "헬멧 착용 여부"), ("비밀번호 힌트 바꿨어요.", "비밀번호 변경 여부"), ("사고 소식 났어요.", "사고 발생 여부"), ("반납 늦게 할까 봐요.", "지연 반납 여부"),
            ("결혼한 것 같아요.", "결혼 여부"), ("퇴사된 줄 알았어요.", "퇴사 여부"), ("퇴사한 걸로 오해받았어요.", "퇴사 여부"), ("퇴사한 셈이에요.", "퇴사 여부"),
            ("퇴사했던 적이 있나 모르겠어요.", "퇴사 여부"), ("결혼했고 이혼했어요.", "결혼 여부"), ("퇴사하고 다시 입사했어요.", "퇴사 여부"),
            ("작년엔 퇴사했고 올해는 다시 다녀요.", "퇴사 여부"), ("흡연했던 건 10년 전이에요.", "흡연 여부"), ("가입되면 연락 준대요.", "가입 여부"),
            ("퇴사하고 말고는 상관없이 되나요?", "퇴사 여부"), ("선배가 여행자 보험에 가입했으면 출장비가 나오나요?", "여행자 보험 가입 여부"),
            ("반려동물 등록 대신 사진만 찍었으면 할인되나요?", "반려동물 등록 여부"),
        ):
            for quote in (message, message.split(".")[0].split("?")[0]):
                self.assertEqual(one(message, cond(label), said(True, quote)).facts, {}, (message, quote))

    def test_taken_back_next_sentence_is_not_yes(self):
        for message in ("퇴사했어요. 아니, 사실 안 했어요.", "퇴사했어요. 농담이에요.", "퇴사했어요. 라고 말하면 되나요?"):
            self.assertEqual(one(message, cond("퇴사 여부"), said(True, "퇴사했어요")).facts, {}, message)

    def test_review_four_is_not_yes(self):
        for message, label, quote in (
            ("와이프 작년에 퇴사했어요.", "퇴사 여부", "작년에 퇴사했어요"), ("걔 어제 퇴사했어요.", "퇴사 여부", "어제 퇴사했어요"),
            ("드라마에서 주인공 어제 퇴사했어요.", "퇴사 여부", "어제 퇴사했어요"), ("소문에 어제 퇴사했어요.", "퇴사 여부", "어제 퇴사했어요"),
            ("뉴스 보니 어제 사고 났어요.", "사고 발생 여부", "어제 사고 났어요"), ("와이프 내년에 퇴사하면 되나요?", "퇴사 여부", "내년에 퇴사하면"),
            ("우리 팀장 경우 퇴사했어요.", "퇴사 여부", "퇴사했어요"), ("팀장 김성일 퇴사했어요.", "퇴사 여부", "퇴사했어요"), ("제 짝꿍 민주 퇴사했어요.", "퇴사 여부", "퇴사했어요"),
            ("남편 얘기예요. 작년에 퇴사했어요. 실업급여 되나요?", "퇴사 여부", "작년에 퇴사했어요"), ("친구 일인데요. 퇴사했어요. 되나요?", "퇴사 여부", "퇴사했어요"),
            ("가정해 볼게요. 퇴사했어요. 그럼 되나요?", "퇴사 여부", "퇴사했어요"), ("회사 사람한테 들었는데 퇴사했어요.", "퇴사 여부", "퇴사했어요"),
            ("꿈을 꿨는데 퇴사했어요.", "퇴사 여부", "퇴사했어요"), ("돈만 있었으면 퇴사했다.", "퇴사 여부", "퇴사했다"),
            ("퇴사했어요. 착각이었어요.", "퇴사 여부", "퇴사했어요"), ("퇴사했어요. 오해였어요.", "퇴사 여부", "퇴사했어요"), ("퇴사했어요. 잘못 썼어요.", "퇴사 여부", "퇴사했어요"),
            ("퇴사했어요. 아 실수, 휴직이에요.", "퇴사 여부", "퇴사했어요"), ("퇴사했어요. 정정합니다. 아직 다녀요.", "퇴사 여부", "퇴사했어요"),
            ("퇴사했는데 취소됐는데 되나요?", "퇴사 여부", "퇴사했는데"), ("퇴사했는데 철회했는데 실업급여 되나요?", "퇴사 여부", "퇴사했는데"),
            ("퇴사했으면 좋았을 텐데 회사에 다니는 중인데 되나요?", "퇴사 여부", "퇴사했으면"), ("퇴사했다면 좋았겠지만 지금 되나요?", "퇴사 여부", "퇴사했다면"),
            ("퇴사했으면 하는데 되나요?", "퇴사 여부", "퇴사했으면"), ("퇴사했으면 하는 바람인데 되나요?", "퇴사 여부", "퇴사했으면"),
            ("퇴사하면 실업급여 되나요? 저는 퇴사 안 했어요.", "퇴사 여부", "퇴사하면"), ("운전면허 있으면 되나요? 저는 없어요.", "운전면허 보유 여부", "운전면허 있으면"),
            ("퇴사한 직원이 생겼는데 사업주 지원금 되나요?", "퇴사 여부", "퇴사한 직원이"), ("근로 계약 작성했어요.", "근로계약서 작성 여부", "근로 계약 작성했어요"),
            ("내일 퇴사했다.", "퇴사 여부", "내일 퇴사했다"), ("내년에 퇴사했어요.", "퇴사 여부", "내년에 퇴사했어요"), ("퇴사했어", "퇴사 여부", "퇴사했어"),
            ("퇴사했어요. 아, 휴직이요.", "퇴사 여부", "퇴사했어요"), ("퇴사하면 어쩌나 걱정인데 되나요?", "퇴사 여부", "퇴사하면"),
        ):
            self.assertEqual(one(message, cond(label), said(True, quote)).facts, {}, message)

    def test_review_five_is_not_yes(self):
        for message, label, quote in (
            ("제 와이프예요. 어제 퇴사했어요.", "퇴사 여부", "어제 퇴사했어요"), ("제 와이프 일이에요. 어제 퇴사했어요.", "퇴사 여부", "어제 퇴사했어요"),
            ("남편이에요. 어제 퇴사했어요.", "퇴사 여부", "어제 퇴사했어요"), ("남편건데요. 어제 퇴사했어요.", "퇴사 여부", "어제 퇴사했어요"),
            ("질문자는 제 신랑입니다. 어제 퇴사했어요.", "퇴사 여부", "어제 퇴사했어요"), ("우리 팀장 건이에요. 퇴사했어요. 되나요?", "퇴사 여부", "퇴사했어요"),
            ("걔 말이에요. 퇴사했어요.", "퇴사 여부", "퇴사했어요"), ("신랑 기준이요. 퇴사했어요.", "퇴사 여부", "퇴사했어요"),
            ("퇴사했는데 회사에서 무효 처리했는데 되나요?", "퇴사 여부", "퇴사했는데"), ("퇴사했는데 사직서가 반려됐는데 되나요?", "퇴사 여부", "퇴사했는데"),
            ("퇴사했는데 회사가 안 받아줬는데 되나요?", "퇴사 여부", "퇴사했는데"), ("퇴사했는데 번복됐는데 실업급여 되나요?", "퇴사 여부", "퇴사했는데"),
            ("어제 퇴사했어요. 근데 회사가 사표를 반려했어요.", "퇴사 여부", "어제 퇴사했어요"),
            ("퇴사했으면 했는데 되나요?", "퇴사 여부", "퇴사했으면"), ("퇴사했으면 해서 그러는데 되나요?", "퇴사 여부", "퇴사했으면"),
            ("임신했으면 해서 그런데 되나요?", "임신 여부", "임신했으면"),
            ("퇴사했어요. 가짜로요.", "퇴사 여부", "퇴사했어요"), ("퇴사했어요. 게임에서요.", "퇴사 여부", "퇴사했어요"), ("퇴사했어요. 예문입니다.", "퇴사 여부", "퇴사했어요"),
            ("퇴사했어요. 서류상으로는요.", "퇴사 여부", "퇴사했어요"), ("퇴사했어요. 라는 문자를 받았어요.", "퇴사 여부", "퇴사했어요"),
            ("퇴사했어요. 를 영어로 번역해 주세요.", "퇴사 여부", "퇴사했어요"), ("퇴사했어요. 이 문장 맞춤법 맞나요?", "퇴사 여부", "퇴사했어요"),
            ("퇴사했다. 고 쓰면 되나요?", "퇴사 여부", "퇴사했다"), ("퇴사하면 남편이 실업급여 되나요?", "퇴사 여부", "퇴사하면"),
            ("퇴사했는데 복직했는데 되나요?", "퇴사 여부", "퇴사했는데"), ("퇴사했다. 이렇게 서류에 쓰면 되나요?", "퇴사 여부", "퇴사했다"), ("2030년에 퇴사했어요.", "퇴사 여부", "퇴사했어요"),
        ):
            self.assertEqual(one(message, cond(label), said(True, quote)).facts, {}, message)

    def test_review_six_other_people_and_doubt_in_the_question(self):
        rule_text = "퇴사한 근로자의 실업급여 지급과 장비 반납"
        for message, quote in (
            ("어제 퇴사했어요. 와이프 얘긴데 되나요?", "어제 퇴사했어요"), ("퇴사했는데 와이프가 했나요?", "퇴사했는데"),
            ("퇴사하면 와이프 실업급여 되나요?", "퇴사하면"), ("퇴사했어요. 휴직이었나요?", "퇴사했어요"), ("퇴사했어요. 맞나요?", "퇴사했어요"),
            ("퇴사했어요. 아마?", "퇴사했어요"), ("퇴사했어요. 로 적어도 되나요?", "퇴사했어요"), ("퇴사했어요. 하면 되나요?", "퇴사했어요"),
            ("퇴사했으면 바라는데 되나요?", "퇴사했으면"), ("퇴사했으면 행복하겠는데 되나요?", "퇴사했으면"),
            ("퇴사했는데 동생도 실업급여 되나요?", "퇴사했는데"), ("퇴사했으면 싶은데 실업급여 되나요?", "퇴사했으면"),
            ("퇴사했다고 하면 실업급여 되나요?", "퇴사했다고"), ("퇴사했어요. 라고 쓰면 되나요?", "퇴사했어요"),
        ):
            self.assertEqual(one(message, cond("퇴사 여부"), said(True, quote), rule_text).facts, {}, message)
        for message, quote in (("퇴사했으면 실업급여 되나요?", "퇴사했으면"), ("어제 퇴사했어요. 실업급여 받을 수 있나요?", "어제 퇴사했어요"),
                               ("퇴사했는데 장비를 반납해야 하나요?", "퇴사했는데")):
            self.assertEqual(one(message, cond("퇴사 여부"), said(True, quote), rule_text).facts, {"k1": True}, message)

    def test_review_seven_is_not_yes(self):
        r1, r2 = "퇴사한 근로자의 실업급여 지급과 장비 반납", "퇴사 장비 반납 규정 실업급여"
        for message, quote, rule_text in (
            ("퇴사했으면 실업급여 받을 수 있었을까요?", "퇴사했으면", r1), ("퇴사했으면 실업급여 받았을까요?", "퇴사했으면", r1),
            ("퇴사했으면 장비 반납했어야 하나요?", "퇴사했으면", r1), ("퇴사했으면 지급되었을까요?", "퇴사했으면", r1),
            ("퇴사했으면 실업급여 지급되었나요?", "퇴사했으면", r1),
            ("퇴사했는데 과장도 실업급여 되나요?", "퇴사했는데", r1), ("퇴사했는데 과장이 실업급여 받나요?", "퇴사했는데", r1),
            ("퇴사했어요. 과장 실업급여 되나요?", "퇴사했어요", r1), ("퇴사했는데 사장도 실업급여 되나요?", "퇴사했는데", r2),
            ("퇴사했어요. 사장 장비 반납해야 하나요?", "퇴사했어요", r2),
            ("퇴사했어요. 퇴사인가요?", "퇴사했어요", r1), ("퇴사했어요. 퇴사였나요?", "퇴사했어요", r1), ("퇴사했는데 퇴사일까요?", "퇴사했는데", r1),
            ("퇴사했어요. 퇴사맞나요?", "퇴사했어요", r1), ("퇴사했는데 퇴사 맞나요?", "퇴사했는데", r2),
            ("퇴사했는데 근로자가 실업급여 받나요?", "퇴사했는데", r1), ("퇴사했으면 하나요?", "퇴사했으면", r1),
            ("퇴사했으면 할까요?", "퇴사했으면", r1), ("퇴사했어요. 의심되나요?", "퇴사했어요", "자의실업 " + r1),
        ):
            self.assertEqual(one(message, cond("퇴사 여부"), said(True, quote), rule_text).facts, {}, message)
        for message, quote in (("퇴사했는데요, 실업급여는 언제 나오나요?", "퇴사했는데요"), ("퇴사했으면 장비를 반납해야 하나요?", "퇴사했으면"),
                               ("퇴사했어요. 실업급여 신청은 어떻게 하나요?", "퇴사했어요")):
            self.assertEqual(one(message, cond("퇴사 여부"), said(True, quote), r1 + " 신청").facts, {"k1": True}, message)

    def test_without_rule_text_only_question_words_follow(self):
        self.assertEqual(one("퇴사했으면 되나요?", cond("퇴사 여부"), said(True, "퇴사했으면"), "").facts, {"k1": True})
        self.assertEqual(one("퇴사했으면 실업급여 되나요?", cond("퇴사 여부"), said(True, "퇴사했으면"), "").facts, {})

    def test_long_message_is_quick(self):
        import time
        started = time.monotonic()
        one("저는 퇴사했어요 " * 222, cond("퇴사 여부"), said(True, "저는 퇴사했어요"))
        self.assertLess(time.monotonic() - started, 1.0)

    def test_frame_yes(self):
        for message, label, quote in (
            ("전입 신고를 했으면 지원금이 나오나요?", "전입 신고 여부", "전입 신고를 했으면"),
            ("이번 학기에 휴학했으면 등록금이 넘어가나요?", "휴학 여부", "휴학했으면"),
            ("지난달에 퇴사했으면 장비를 돌려줘야 하나요?", "퇴사 여부", "지난달에 퇴사했으면"),
            ("여행자 보험에 가입했으면 출장비가 나오나요?", "여행자 보험 가입 여부", "여행자 보험에 가입했으면"),
            ("해외 연수에 참가했고 연수 일수가 7일이면 수당이 나오나요?", "해외 연수 참가 여부", "해외 연수에 참가했고"),
            ("반려동물을 등록했으면 할인되나요?", "반려동물 등록 여부", "반려동물을 등록했으면"),
            ("통근 버스를 탔으면 교통비가 빠지나요?", "통근 버스 탑승 여부", "통근 버스를 탔으면"),
            ("저는 어제 야근했어요. 식비가 나오나요?", "야근 여부", "어제 야근했어요"),
            ("퇴사하면 장비를 돌려줘야 하나요?", "퇴사 여부", "퇴사하면"),
            ("3월에 퇴사했어요. 실업급여 되나요?", "퇴사 여부", "3월에 퇴사했어요"),
            ("장비를 돌려줘야 하나요?\n네, 퇴사했어요.", "퇴사 여부", "퇴사했어요"),
        ):
            self.assertEqual(one(message, cond(label), said(True, quote)).facts, {"k1": True}, message)

    def test_one_letter_word_of_the_name_may_stand_between(self):
        # A08: 이름의 한 글자 낱말(「중」)이 메시지에서 이름 낱말 사이에 그대로 있어도 받는다.
        for message, label, quote, rule_text in (
            ("납입기간 중 해지하면 해약환급금이 있나요?", "납입기간 중 해지 여부", "납입기간 중 해지하면", "납입기간 내 중도해지 시 해약환급금 없음 규칙"),
            ("저는 근무 시간 중 외출했어요. 수당이 빠지나요?", "근무 시간 중 외출 여부", "근무 시간 중 외출했어요", "근무 시간 중 외출 시 수당 공제 규칙"),
        ):
            self.assertEqual(one(message, cond(label), said(True, quote), rule_text).facts, {"k1": True}, message)

    def test_one_letter_word_not_in_the_name_is_still_refused(self):
        rule_text = "납입기간 내 중도해지 시 해약환급금 없음 규칙"
        for message, quote in (("납입기간 후 해지하면 해약환급금이 있나요?", "납입기간 후 해지하면"),
                               ("납입기간 전 해지하면 해약환급금이 있나요?", "납입기간 전 해지하면")):
            self.assertEqual(one(message, cond("납입기간 중 해지 여부"), said(True, quote), rule_text).facts, {}, message)


class ConditionTests(unittest.TestCase):
    @staticmethod
    def item(key):
        return {"subject": key, "datatype": "boolean", "operator": "EQUALS", "value": True}

    def call(self, formal, names=None, **over):
        self.calls = []

        def call(tool, arguments):
            self.calls.append((tool, dict(arguments)))
            if tool == "ruleset_get":
                return {**row(1), "formal": formal, "provenance": APPROVED, **over}
            label = (names or {}).get(arguments["concept_id"])
            if label is None:
                raise McpError("NOT_FOUND")
            return {"concept_id": arguments["concept_id"], "label": label, "node_type": "PROPERTY", "provenance": APPROVED}

        return call

    def test_exceptions_are_read(self):
        call = self.call({"if": [self.item("a")], "then": [], "unless": [{"conditions": [self.item("b")]}]}, {"a": "예약 여부", "b": "관리자 여부"})
        self.assertEqual([(c.key, c.label) for c in read_conditions(call, [rule(1)])], [("a", "예약 여부"), ("b", "관리자 여부")])

    def test_name_lookup_once_per_property(self):
        call = self.call({"if": [self.item("a"), self.item("a")], "then": [], "unless": []}, {"a": "예약 여부"})
        got = read_conditions(call, [rule(1)])
        self.assertEqual((len(got), len(got[0].items)), (1, 2))
        self.assertEqual([tool for tool, _ in self.calls], ["ruleset_get", "ontology_get_concept"])

    def test_missing_name_is_none(self):
        self.assertIsNone(read_conditions(self.call({"if": [self.item("a")]}), [rule(1)])[0].label)

    def test_rule_revision_must_match(self):
        with self.assertRaises(Stale):
            read_conditions(self.call({"if": []}, revision=2), [rule(1)])

    def test_unapproved_rule_fails(self):
        with self.assertRaises(ValueError):
            read_conditions(self.call({"if": []}, provenance="DRAFT"), [rule(1)])

    def test_13_conditions_fail(self):
        for count in (12, 13):
            keys = [f"k{n}" for n in range(count)]
            call = self.call({"if": [self.item(key) for key in keys]}, {key: key for key in keys})
            if count == 12:
                self.assertEqual(len(read_conditions(call, [rule(1)])), 12)
            else:
                with self.assertRaises(McpError) as caught:
                    read_conditions(call, [rule(1)])
                self.assertEqual(caught.exception.code, "LIMIT_EXCEEDED")



class AliasTests(unittest.TestCase):
    """다른 이름 표기(이름 풀기·공통 동의어)와 묻는 문장 안의 부정 꾸밈말(WO-N13 4차 놓침)."""

    ADDRESS = "주소·연락처 변경 시 지체 없는 통지 안내 요구"
    DAYS = "1회 입원당 사용일수 180일 최고 한도 적용 1회 입원당 사용일수가 180일 최고 한도를 초과하면 입원간병인사용급여금을 적용하지 않음"
    WAIVER = "장해지급률 합산 50% 이상 시 차회 이후 보험료 납입면제"
    NURSE = "간병인을 사용하지 않은 날은 입원간병인사용급여금 미지급"

    def keep(self, message, condition, answer, rule_text, expected):
        self.assertEqual(one(message, condition, answer, rule_text).facts, {"k1": expected}, message)

    def drop(self, message, condition, answer, rule_text):
        self.assertEqual(one(message, condition, answer, rule_text).facts, {}, message)

    def test_missed_in_review_four_are_kept(self):
        address = cond("주소 또는 연락처 변경 여부")
        self.keep("주소를 바꿨으면 회사에 알려야 하나요?", address, said(True, "주소를 바꿨으면"), self.ADDRESS, True)
        self.keep("연락처가 바뀌었으면 보험회사에 알려야 하나요?", address, said(True, "연락처가 바뀌었으면"), self.ADDRESS, True)
        days = cond("1회 입원당 사용일수", "integer", 180, operator="GREATER_THAN")
        self.keep("1회 입원에 간병인을 200일 썼으면 한도가 적용되나요?", days, said(200, "200일"), self.DAYS, 200)
        self.keep("간병인을 30일 썼으면 간병인 사용일수 한도 안인가요?", days, said(30, "30일"), self.DAYS, 30)
        self.keep("간병인을 쓰지 않은 날도 급여금이 나오나요?", cond("간병인 실제 사용 여부", "boolean", False),
                  said(False, "간병인을 쓰지 않은 날"), self.NURSE, False)

    def test_two_conditions_of_one_rule(self):
        same, rate = cond("동일 재해 또는 재해 이외 동일 원인 여부", key="k1"), cond("장해지급률 합산 50% 이상 여부", key="k2")
        message = "같은 사고로 장해지급률 합계가 50% 이상이면 보험료가 면제되나요?"
        got = read_facts([same, rate], message, Ask(said(True, "같은 사고로"), said(True, "장해지급률 합계가 50% 이상이면")), rule_text=self.WAIVER)
        self.assertEqual(got.facts, {"k1": True, "k2": True})

    def test_too_long_name_is_still_missed(self):
        self.drop("1종 계약을 납입기간 중 해지하면 해약환급금이 있나요?", cond("1종(무해약환급금형) 중도 해지 시 해약환급금 미지급 구간 해당 여부"),
                  said(True, "납입기간 중 해지하면"), "1종(무해약환급금형)의 납입기간 내 중도해지 시 해약환급금 없음 규칙")

    def test_unseen_phrasings_written_before_the_change(self):
        self.keep("전화번호를 바꿨으면 신고해야 하나요?", cond("주민등록 주소 또는 전화번호 변경 여부"), said(True, "전화번호를 바꿨으면"),
                  "주소·전화번호 변경 신고", True)
        self.keep("근무 시간이 바뀌었으면 수당이 바뀌나요?", cond("근무 장소 또는 근무 시간 변경 여부"), said(True, "근무 시간이 바뀌었으면"),
                  "근무 시간 변경 시 수당 재산정", True)
        self.keep("출장비 합계가 30만원 이상이면 결재를 받아야 하나요?", cond("출장비 합산 30만원 이상 여부"), said(True, "출장비 합계가 30만원 이상이면"),
                  "출장비 합산 30만원 이상 시 결재", True)
        self.keep("연차를 쓰지 않은 달도 수당이 나오나요?", cond("연차 사용 여부", "boolean", False), said(False, "연차를 쓰지 않은 달"),
                  "연차를 사용하지 않은 달은 수당 지급", False)
        self.keep("하루 9시간 근무했으면 초과 수당이 나오나요?", cond("1일 근무 시간", "integer", 8, operator="GREATER_THAN"), said(9, "9시간"),
                  "1일 근무 시간 8시간 초과 시 초과 수당", 9)

    def test_aliases_do_not_open_new_holes(self):
        address = cond("주소 또는 연락처 변경 여부")
        for message, quote in (("연락처 변경을 하려는데 알려야 하나요?", "연락처 변경을"), ("주소를 바꿨으면 와이프도 알려야 하나요?", "주소를 바꿨으면"),
                               ("주소를 바꿀 예정이면 알려야 하나요?", "주소를 바꿀"), ("남편 주소가 바뀌었으면 알려야 하나요?", "주소가 바뀌었으면"),
                               ("주소를 바꿨는지 알려야 하나요?", "주소를 바꿨는지"), ("주소 변경이요?", "주소 변경")):
            self.drop(message, address, said(True, quote), self.ADDRESS)
        days = cond("1회 입원당 사용일수", "integer", 180, operator="GREATER_THAN")
        for message, quote in (("간병인을 200일 쓸 예정이면 한도가 적용되나요?", "200일"), ("200일 썼다고 하면 한도가 적용되나요?", "200일"),
                               ("간병인을 200일 전에 썼으면 한도가 적용되나요?", "200일"), ("200일 지나서 썼으면 한도가 적용되나요?", "200일")):
            self.drop(message, days, said(200, quote), self.DAYS)
        nurse = cond("간병인 실제 사용 여부", "boolean", False)
        for message, quote in (("간병인을 쓰지 않은 날이 있었나요?", "간병인을 쓰지 않은 날"), ("간병인을 쓰지 않은 날은 언제인가요?", "간병인을 쓰지 않은 날"),
                               ("남편이 간병인을 쓰지 않은 날도 나오나요?", "간병인을 쓰지 않은 날")):
            self.drop(message, nurse, said(False, quote), self.NURSE)
        same, rate = cond("동일 재해 또는 재해 이외 동일 원인 여부", key="k1"), cond("장해지급률 합산 50% 이상 여부", key="k2")
        for message, first, second in (("같은 사고였나요?", "같은 사고", "같은 사고"),
                                       ("남편이 같은 사고로 장해지급률 합계가 50% 이상이면 면제되나요?", "같은 사고로", "장해지급률 합계가 50% 이상이면"),
                                       ("같은 사고로 남편 장해지급률 합계가 50% 이상이면 면제되나요?", "같은 사고로", "장해지급률 합계가 50% 이상이면"),
                                       ("같은 사고로 다쳤으면 면제되나요?", "같은 사고로", "같은 사고로")):
            got = read_facts([same, rate], message, Ask(said(True, first), said(True, second)), rule_text=self.WAIVER)
            self.assertEqual(got.facts, {}, message)



class AliasReviewTests(unittest.TestCase):
    """다른 이름 표기 검토에서 찾은 구멍(숫자 뒤 동사, 「~지 않은 날도」, 「·」 풀기)."""

    DAYS = "1회 입원당 사용일수 180일 최고 한도 적용 1회 입원당 사용일수가 180일 최고 한도를 초과하면 입원간병인사용급여금을 적용하지 않음"
    NURSE = "간병인을 사용하지 않은 날은 입원간병인사용급여금 미지급 간병인을 사용하지 않은 날에 대해서는 입원간병인사용급여금을 지급하지 않음"

    def test_number_after_verb_needs_a_clean_sentence(self):
        days = cond("1회 입원당 사용일수", "integer", 180, operator="GREATER_THAN")
        for message in ("남편이 간병인을 200일 썼으면 한도가 적용되나요?", "친구가 200일 썼는데 한도가 적용되나요?",
                        "1회 입원에 휴대폰을 200일 썼으면 한도가 적용되나요?", "연차를 200일 썼으면 간병인 한도가 적용되나요?",
                        "간병인을 200일 쓰고 싶은데 한도가 적용되나요?", "간병인을 200일 썼으면 좋겠는데 한도가 적용되나요?",
                        "만약 간병인을 200일 썼으면 한도가 적용되나요?", "간병인을 200일 썼으면 남편도 한도가 적용되나요?",
                        "간병인을 200일 썼으면 한도가 적용되나요? 저는 아직 안 썼어요."):
            self.assertEqual(one(message, days, said(200, "200일"), self.DAYS).facts, {}, message)
        for label, message, value, rule_text in (("야간 근무 시간", "낮에 9시간 일했으면 야간 수당 나오나요?", 9, "야간 근무 시간 4시간 초과 시 야간 수당"),
                                                 ("보험금 수령 횟수", "검사를 3번 받았으면 지급되나요?", 3, "보험금 수령 횟수 제한"),
                                                 ("주소 변경 횟수", "직장이 3번 바뀌었으면 알려야 하나요?", 3, "주소 변경 횟수 통지"),
                                                 ("안전모 착용 횟수", "모자를 3번 썼으면 되나요?", 3, "안전모 착용 횟수 확인")):
            self.assertEqual(one(message, cond(label, "integer", 1, operator="GREATER_THAN"), said(value, message.split()[1]), rule_text).facts, {}, message)
        self.assertEqual(one("1회 입원에 간병인을 200일 썼으면 한도가 적용되나요?", days, said(200, "200일"), self.DAYS).facts, {"k1": 200})

    def test_not_used_day_needs_a_clean_sentence(self):
        nurse = cond("간병인 실제 사용 여부", "boolean", False)
        for message, quote in (("와이프가 간병인을 쓰지 않은 날도 급여금이 나오나요?", "간병인을 쓰지 않은 날"),
                               ("신랑이 간병인을 쓰지 않은 날도 급여금이 나오나요?", "간병인을 쓰지 않은 날"),
                               ("다른 사람이 간병인을 쓰지 않은 날도 급여금이 나오나요?", "간병인을 쓰지 않은 날"),
                               ("간병인을 쓰지 않은 날도 남편은 급여금이 나오나요?", "간병인을 쓰지 않은 날"),
                               ("간병인을 쓰지 않은 날도 급여금이 나오나요? 저는 매일 썼어요.", "간병인을 쓰지 않은 날"),
                               ("간병인을 쓰지 않은 날도 있나요?", "간병인을 쓰지 않은 날"),
                               ("간병인을 쓰지 않은 기간에는 얼마인가요?", "간병인을 쓰지 않은 기간"),
                               ("간병인을 쓰지 않은 때도 되는지 궁금해요", "간병인을 쓰지 않은 때"),
                               ("내년에 간병인을 쓰지 않은 날도 급여금이 나오나요?", "간병인을 쓰지 않은 날"),
                               ("간병인 교육을 받지 않은 날도 급여금이 나오나요?", "간병인 교육을 받지 않은 날"),
                               ("간병인이 오지 않은 날도 급여금이 나오나요?", "간병인이 오지 않은 날"),
                               ("간병인 급여를 못한 날도 급여금이 나오나요?", "간병인 급여를 못한 날"),
                               ("간병인 실제 사용을 확인하지 않은 날도 급여금이 나오나요?", "간병인 실제 사용을 확인하지 않은 날")):
            self.assertEqual(one(message, nurse, said(False, quote), self.NURSE).facts, {}, message)

    def test_middle_dot_is_not_or(self):
        for label, message, quote in (("부부·자녀 동반 여부", "자녀 동반하면 할인되나요?", "자녀 동반하면"),
                                      ("주민등록·실거주 일치 여부", "주민등록이 일치하면 지원금이 나오나요?", "주민등록이 일치하면"),
                                      ("주계약·특약 동시 해지 여부", "특약 동시 해지하면 환급되나요?", "특약 동시 해지하면")):
            self.assertEqual(one(message, cond(label), said(True, quote), label + " 할인 지원금 환급").facts, {}, message)

    def test_every_one_word_choice_gets_the_tail(self):
        label, rule_text = "주소 또는 직장 또는 연락처 변경 여부", "주소·직장·연락처 변경 시 통지"
        for message, quote in (("직장이면 통지해야 하나요?", "직장이면"), ("직장했으면 통지해야 하나요?", "직장했으면")):
            self.assertEqual(one(message, cond(label), said(True, quote), rule_text).facts, {}, message)
        self.assertEqual(one("직장을 바꿨으면 통지해야 하나요?", cond(label), said(True, "직장을 바꿨으면"), rule_text).facts, {"k1": True})

    def test_minor_findings(self):
        self.assertEqual(one("본인 완료했으면 되나요?", cond("본인 확인 완료 여부"), said(True, "본인 완료했으면"), "본인 확인 완료").facts, {})
        self.assertEqual(one("연락처가 바뀌었으면 회사가 알려야 하나요?", cond("주소 또는 연락처 변경 여부"), said(True, "연락처가 바뀌었으면"),
                             "주소·연락처 변경 시 지체 없는 통지 안내 요구").facts, {})



class FactPromptTests(unittest.TestCase):
    """사실 뽑기 지시문의 예시(5차 뒤 원인 조사: 가정형 예/아니오를 AI가 「묻기만 함」으로 봄)."""

    PARKING = "주차 등록 시 주차 요금 무료 주차 등록 차량은 주차 요금을 내지 않음 주차 시간"

    def test_examples_show_yes_no_suppositions_and_a_pure_question(self):
        from daon2_user_api.question_rule_first import FACT_EXAMPLES, FACT_SYSTEM
        got = {(condition, message): result for condition, message, result in FACT_EXAMPLES}
        self.assertEqual(got[("주차 등록 여부 (예/아니오)", "주차 등록을 했으면 무료인가요?")], said(True, "주차 등록을 했으면"))
        self.assertEqual(got[("주차 등록 여부 (예/아니오)", "주차 등록을 하지 않았으면 요금을 내나요?")], said(False, "주차 등록을 하지 않았으면"))
        self.assertEqual(got[("주차 등록 여부 (예/아니오)", "주차 등록을 해야 하나요?")], {"status": "asked_only"})
        self.assertEqual(got[("주차 등록 여부 (예/아니오)", "친구가 주차 등록을 안 했으면 요금을 내나요?")], {"status": "not_said"})
        for condition, message, result in FACT_EXAMPLES:
            self.assertIn(message, FACT_SYSTEM)
            self.assertIn(json.dumps(json.dumps(result, ensure_ascii=False, separators=(",", ":")), ensure_ascii=False), FACT_SYSTEM)
        self.assertIn("even when the sentence ends as a question", FACT_SYSTEM)
        self.assertIn("the user's own case", FACT_SYSTEM)

    def test_general_supposition_is_taught_as_said(self):
        from daon2_user_api.question_rule_first import FACT_EXAMPLES, FACT_SYSTEM
        got = {(condition, message): result for condition, message, result in FACT_EXAMPLES}
        self.assertEqual(got[("주차 등록 여부 (예/아니오)", "주차 등록을 하면 요금은 어떻게 정하나요?")], said(True, "주차 등록을 하면"))
        self.assertIn("a general case", FACT_SYSTEM)

    def test_examples_do_not_use_acceptance_question_words(self):
        from daon2_user_api.question_rule_first import FACT_SYSTEM
        for word in ("간병", "주소", "연락처", "보험", "계약", "장해", "해지", "해약", "입원", "사고", "급여", "분류", "수익자", "사망"):
            self.assertNotIn(word, FACT_SYSTEM, word)

    def test_code_checks_keep_what_the_examples_teach(self):
        from daon2_user_api.question_rule_first import FACT_EXAMPLES
        for condition, message, result in FACT_EXAMPLES:
            if result.get("status") != "said" or "(예/아니오)" not in condition:
                continue
            label = condition.rsplit(" (", 1)[0]
            got = one(message, cond(label), result, self.PARKING)
            self.assertEqual(got.facts, {"k1": result["value"]}, message)



class SecondReadingTests(unittest.TestCase):
    """사실 읽기 흔들림(8차·A07 재확인): 같은 입력에 「묻기만 함」과 「말함」이 갈린다. 예/아니오의 「묻기만 함」만 다시 묻고 세 번 중 두 번이어야 쓴다."""

    MESSAGE = "주차 등록을 했으면 무료인가요?"
    QUOTE = "주차 등록을 했으면"
    ASKED, NOT_SAID = {"status": "asked_only"}, {"status": "not_said"}

    def read(self, *answers, condition=None):
        ask = Ask(*answers)
        return read_facts([condition or cond("주차 등록 여부")], self.MESSAGE, ask, rule_text=FactPromptTests.PARKING), ask

    def test_asked_only_then_two_said_counts(self):
        got, ask = self.read(self.ASKED, said(True, self.QUOTE), said(True, self.QUOTE))
        self.assertEqual(got.facts, {"k1": True})
        self.assertEqual(got.results["k1"], "used")
        self.assertEqual(len(ask.prompts), 3)
        self.assertEqual(len(set(ask.prompts)), 1)

    def test_one_said_out_of_three_is_not_used(self):
        for third in (self.ASKED, self.NOT_SAID):
            got, ask = self.read(self.ASKED, said(True, self.QUOTE), third)
            self.assertEqual((got.facts, got.results["k1"], len(ask.prompts)), ({}, "asked_only", 3), third)

    def test_two_unsaid_readings_stop_at_two_calls(self):
        for second in (self.ASKED, self.NOT_SAID):
            got, ask = self.read(self.ASKED, second)
            self.assertEqual((got.facts, got.results["k1"], len(ask.prompts)), ({}, "asked_only", 2), second)

    def test_said_readings_with_different_values_are_not_used(self):
        got, _ = self.read(self.ASKED, said(True, self.QUOTE), said(False, self.QUOTE))
        self.assertEqual((got.facts, got.results["k1"]), ({}, "asked_only"))

    def test_first_said_or_not_said_is_read_once(self):
        _, ask = self.read(said(True, self.QUOTE))
        self.assertEqual(len(ask.prompts), 1)
        # 「질문에 없음」은 조건 이름이 메시지에 보이지 않을 때만 한 번으로 끝낸다.
        ask = Ask(self.NOT_SAID)
        read_facts([cond("주차 등록 여부")], "주차장 조명은 누가 고치나요?", ask, rule_text=FactPromptTests.PARKING)
        self.assertEqual(len(ask.prompts), 1)

    def test_not_said_is_asked_again_when_the_name_is_in_the_message(self):
        # A09: 「같은 사고로」는 공통 동의어로 「동일 재해」와 같은 표기인데 AI가 「질문에 없음」으로 읽었다(9회 중 5회).
        got, ask = self.read(self.NOT_SAID, said(True, self.QUOTE), said(True, self.QUOTE))
        self.assertEqual((got.facts, got.results["k1"], len(ask.prompts)), ({"k1": True}, "used", 3))
        self.assertEqual(got.rereads, {"k1": "not_said>said>said"})
        got, ask = self.read(self.NOT_SAID, said(True, self.QUOTE), self.ASKED)
        self.assertEqual((got.facts, got.results["k1"]), ({}, "not_said"))  # 세 번 중 두 번이 아니면 처음 읽은 결과
        got, ask = self.read(self.NOT_SAID, self.NOT_SAID)
        self.assertEqual((got.results["k1"], len(ask.prompts)), ("not_said", 2))

    def test_not_said_asked_again_takes_only_yes(self):
        # 검토 Important: 「아니요」는 틀 검사가 약해 「서면 동의가 없으면 무효인가요?」의 가정이 「아니요」로 쓰일 수 있다.
        quote = "주차 등록을 안 했으면"
        ask = Ask(self.NOT_SAID, said(False, quote), said(False, quote))
        got = read_facts([cond("주차 등록 여부")], "주차 등록을 안 했으면 무료인가요?", ask, rule_text=FactPromptTests.PARKING)
        self.assertEqual((got.facts, got.results["k1"]), ({}, "not_said"))
        self.assertEqual(got.rereads, {"k1": "not_said>said>said"})

    def test_name_seen_in_verb_and_adjective_forms(self):
        # 검토 Important: 「동일한」, 「등록했으면」도 이름이 보이는 것으로 본다(다시 물을지만 정한다).
        for message, label in (("동일한 사고로 지급률 합계가 50% 이상이면 면제되나요?", "동일 재해 또는 재해 이외 동일 원인 여부"),
                               ("주차 등록했으면 무료인가요?", "주차 등록 여부")):
            ask = Ask(self.NOT_SAID, self.NOT_SAID)
            read_facts([cond(label)], message, ask, rule_text=FactPromptTests.PARKING)
            self.assertEqual(len(ask.prompts), 2, message)

    def test_name_seen_through_common_alias(self):
        ask = Ask(self.NOT_SAID, self.NOT_SAID)
        read_facts([cond("동일 재해 또는 재해 이외 동일 원인 여부")], "같은 사고로 지급률 합계가 50% 이상이면 면제되나요?", ask, rule_text="보험료 납입면제")
        self.assertEqual(len(ask.prompts), 2)
        ask = Ask(self.NOT_SAID)
        read_facts([cond("동일 재해 또는 재해 이외 동일 원인 여부")], "지급률 합계가 50% 이상이면 면제되나요?", ask, rule_text="보험료 납입면제")
        self.assertEqual(len(ask.prompts), 1)

    def test_not_said_of_numbers_is_read_once(self):
        ask = Ask(self.NOT_SAID)
        read_facts([cond("주차 시간", "integer", 2)], "주차 시간이 길면 요금이 오르나요?", ask, rule_text=FactPromptTests.PARKING)
        self.assertEqual(len(ask.prompts), 1)

    def test_numbers_are_read_once(self):
        got, ask = self.read(self.ASKED, condition=cond("주차 시간", "integer", 2))
        self.assertEqual((got.facts, got.results["k1"], len(ask.prompts)), ({}, "asked_only", 1))

    def test_later_said_still_needs_its_quote_in_the_message(self):
        got, _ = self.read(self.ASKED, said(True, "등록을 마쳤다면"), said(True, "등록을 마쳤다면"))
        self.assertEqual(got.facts, {})
        self.assertNotEqual(got.results["k1"], "used")

    def test_unreadable_later_reading_keeps_the_first(self):
        for answers in ((self.ASKED, None, None), (self.ASKED, {"status": "maybe"}),
                        (self.ASKED, said(True, self.QUOTE), None, None), (self.ASKED, said(True, self.QUOTE), {"status": "maybe"})):
            got, _ = self.read(*answers)
            self.assertEqual((got.facts, got.results["k1"]), ({}, "asked_only"), answers)

    def test_unreadable_first_reading_still_fails(self):
        with self.assertRaises(ValueError):
            self.read(None, None)

    def test_readings_are_kept_for_the_record(self):
        got, _ = self.read(self.ASKED, said(True, self.QUOTE), said(True, self.QUOTE))
        self.assertEqual(got.rereads, {"k1": "asked_only>said>said"})
        got, _ = self.read(self.ASKED, self.NOT_SAID)
        self.assertEqual(got.rereads, {"k1": "asked_only>not_said"})
        got, _ = self.read(said(True, self.QUOTE))
        self.assertEqual(got.rereads, {})

    def test_at_most_two_conditions_are_asked_again(self):
        three = [cond("주차 등록 여부", key=key) for key in ("a", "b", "c")]
        ask = Ask(self.ASKED, self.NOT_SAID, self.ASKED, self.NOT_SAID, self.ASKED)
        got = read_facts(three, self.MESSAGE, ask, rule_text=FactPromptTests.PARKING)
        self.assertEqual(len(ask.prompts), 5)
        self.assertEqual(set(got.rereads), {"a", "b"})
        self.assertEqual(got.results["c"], "asked_only")

    def test_new_example_passes_the_code_checks(self):
        got = one("주차 등록을 하면 요금은 어떻게 정하나요?", cond("주차 등록 여부"), said(True, "주차 등록을 하면"), FactPromptTests.PARKING)
        self.assertEqual(got.facts, {"k1": True})


class FalseOwnCaseTests(unittest.TestCase):
    """「아니요」도 사용자 본인의 일이어야 한다(5차 뒤 지시문 예시 검토의 치명 지적)."""

    PARKING = "주차 등록 시 주차 요금 무료 주차 등록 차량은 주차 요금을 내지 않음 주차 시간"

    def test_others_wishes_and_pure_questions_are_not_a_no(self):
        for message, quote in (("남편이 주차 등록을 안 했으면 요금 내나요?", "주차 등록을 안 했으면"),
                               ("와이프가 주차 등록을 하지 않았으면 요금을 내나요?", "주차 등록을 하지 않았으면"),
                               ("주차 등록을 하지 않았으면 좋겠는데 요금 내나요?", "주차 등록을 하지 않았으면"),
                               ("주차 등록을 안 했는지 확인하려면?", "주차 등록을 안 했는지"),
                               ("주차 등록을 안 했으면 요금 내나요? 친구 얘기예요.", "주차 등록을 안 했으면"),
                               ("만약 주차 등록을 안 했으면 요금 내나요?", "주차 등록을 안 했으면"),
                               ("주차 등록을 안 할 예정인데 요금 내나요?", "주차 등록을 안 할 예정인데")):
            self.assertEqual(one(message, cond("주차 등록"), said(False, quote), self.PARKING).facts, {}, message)

    def test_own_no_is_kept(self):
        for message, quote in (("주차 등록을 하지 않았으면 요금을 내나요?", "주차 등록을 하지 않았으면"),
                               ("저는 주차 등록을 안 했어요. 요금 내나요?", "주차 등록을 안 했어요")):
            self.assertEqual(one(message, cond("주차 등록"), said(False, quote), self.PARKING).facts, {"k1": False}, message)


class StatedWordsTests(unittest.TestCase):
    """답 근거 글에 둘 「질문의 말」: 확인한 숫자와 단위만 담는다(A03)."""
    DAYS = "1회 입원당 사용일수 180일 최고 한도 적용 1회 입원당 사용일수가 180일 최고 한도를 초과하면 입원간병인사용급여금을 적용하지 않음"
    days = cond("1회 입원당 사용일수", "integer", 180, operator="GREATER_THAN")

    def test_number_keeps_only_its_number_and_unit(self):
        for quote in ("200일", "간병인을 200일 썼으면"):
            reading = one("1회 입원에 간병인을 200일 썼으면 한도가 적용되나요?", self.days, said(200, quote), self.DAYS)
            self.assertEqual((reading.facts, reading.quotes), ({"k1": 200}, {"k1": "200일"}), quote)

    def test_other_numbers_in_a_long_quote_are_not_kept(self):
        message = "1회 입원에 간병인을 200일 썼으면 365일 한도가 적용되나요?"
        reading = one(message, self.days, said(200, message), self.DAYS)
        self.assertEqual(reading.facts, {"k1": 200})
        self.assertEqual(reading.quotes, {"k1": "200일"})

    def test_yes_no_and_dropped_facts_have_no_words(self):
        reading = one("주차 등록을 했으면 무료인가요?", cond("주차 등록 여부"), said(True, "주차 등록을 했으면"),
                      "주차 등록 시 주차 요금 무료 주차 등록 차량은 주차 요금을 내지 않음 주차 시간")
        self.assertEqual((reading.facts, reading.quotes), ({"k1": True}, {}))
        dropped = one("친구가 간병인을 200일 썼는데 한도가 적용되나요?", self.days, said(200, "200일"), self.DAYS)
        self.assertEqual((dropped.facts, dropped.quotes), ({}, {}))


if __name__ == "__main__":
    unittest.main()
