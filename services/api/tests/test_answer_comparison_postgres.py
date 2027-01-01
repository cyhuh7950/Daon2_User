"""실제 Postgres에서 답변 비교의 저장·이어받기·권한을 확인한다(WO-N18, 이관 0100)."""
import json
import os
import threading
import uuid

import psycopg
import pytest

from daon2_user_api.answer_comparison import DOCUMENTS, ONTOLOGY, ArmRun, Case, Compared, Edition, ModelCall
from daon2_user_api.answer_comparison_store import ADMIN, WORKER, AnswerComparisonError, AnswerComparisonQueue, AnswerComparisonStore, ComparisonContext
from daon2_user_api.answer_comparison_worker import AnswerComparisonWorker
from daon2_user_api.cloud_storage import CloudDatabaseError, PostgresCloudStore
from daon2_user_api.question_answerability import JUDGMENT_GUIDE, MISSING_PREFIX

DSN = os.environ.get("DAON_STUDIO_TEST_APP_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="DAON_STUDIO_TEST_APP_DSN not set")
PACKAGE = {"project_id": "p", "project_name": "사업", "work_package_id": "w", "work_package_name": "약관"}
MODEL = {"mode": "default", "connection_id": "c", "model_id": "m", "reasoning_level": None, "label": "연결 · m"}
CASES = [{"id": f"A{n}", "group": "가능" if n < 3 else "없음", "question": f"질문 {n}", "answer": f"비밀정답{n}", "condition": "비밀조건", "sources": ["비밀근거"]} for n in range(1, 4)]
ED = Edition(frozenset({("d", "v", "r")}), frozenset({("rule", "x")}))
ALL = {item: "right" for item in ("content", "basis", "condition")}


def right_for(pair, arm):
    """시험에서만 안다: 저장된 자리를 읽어 그 갈래에 만점을 준다."""
    return {side: dict(ALL) if name == arm else {**ALL, "content": "wrong"} for side, name in pair.items()}


def arm(name, **given):
    made = dict(outcome="answered", answer="이렇게 답한다", calls=(ModelCall("h", "m", "m"),), question_sent=True, fresh=True, ontology_checked=name == ONTOLOGY, seconds=3.0,
                cited=("본문",), sources=(("약관", 3),), documents=frozenset({("d", "v")}))
    return ArmRun(name, **{**made, **given})


class FakeRunner:
    def __init__(self, job, gate, arms=arm, blocked=None, model=("c", "m")):
        self.job, self.gate, self._arm, self._blocked, self._model, self.asked = job, gate, arms, blocked, model, []

    def blocked(self):
        return self._blocked

    def model_in_use(self):
        return self._model

    def ask(self, question, name):
        self.gate.begin()
        self.gate.model()
        self.asked.append((question, name))
        return self._arm(name)

    def edition(self):
        return ED


@pytest.fixture()
def world():
    cloud = PostgresCloudStore(DSN, min_size=1, max_size=4)
    ctx = ComparisonContext(f"ac-{uuid.uuid4().hex[:10]}", "ws", "admin")
    store = AnswerComparisonStore(cloud)
    made = store.save_set(ctx, name="세트", package=PACKAGE, cases=CASES, key="k" * 16)
    yield store, cloud, ctx, made["set_id"]
    for run in store.runs(ctx):
        store.stop(ctx, run["run_id"])
        with cloud._transaction(scope_of(ctx)) as db:
            db.execute("UPDATE answer_comparison_runs SET state='stopped' WHERE run_id=%s", (run["run_id"],))
        store.delete_run(ctx, run["run_id"])
    cloud.close()


def scope_of(ctx, capability=ADMIN):
    from daon2_user_api.cloud_storage import CloudAccessContext
    return CloudAccessContext(ctx.tenant_id, ctx.workspace_id, ctx.actor_id, capability)


def begin(store, ctx, set_id, rounds=1, limit=None, key=None):
    return store.start(ctx, key=key or uuid.uuid4().hex, set_id=set_id, model=MODEL, rounds=rounds, call_limit=limit)["run_id"]


def work(cloud, **options):
    made = []

    def runner(job, gate):
        made.append(FakeRunner(job, gate, **options))
        return made[-1]
    AnswerComparisonWorker(AnswerComparisonQueue(cloud, "w1"), runner, lambda _job: True, threading.Event()).run_once()
    return made[0] if made else None


def code(call):
    with pytest.raises(AnswerComparisonError) as caught:
        call()
    return caught.value.code


def test_a_run_goes_to_the_end_and_is_judged_blind(world):
    store, cloud, ctx, set_id = world
    run = begin(store, ctx, set_id, rounds=2)
    runner = work(cloud)
    assert "비밀" not in json.dumps([runner.job.cases, runner.job.package, runner.job.model], ensure_ascii=False)  # 답을 만드는 쪽에는 정답이 가지 않는다
    assert [name for _q, name in runner.asked[:4]] == [ONTOLOGY, DOCUMENTS, DOCUMENTS, ONTOLOGY] and len(runner.asked) == 12
    done = store.read_run(ctx, run)
    assert (done["state"], done["done"], done["total"], done["calls"], done["summary"]["waiting"]) == ("done", 6, 6, 12, 6)
    assert done["pair_seconds"] == 66  # 두 답 3초씩과 쉬는 1분
    hidden = store.pair(ctx, run, "A1", 1)
    text = json.dumps(hidden, ensure_ascii=False)
    assert hidden["revealed"] is False and not any(word in text for word in ("arms", "first_arm", "guessable", "seconds", "outcome", "calls", "tools", "side_arms", "\"rule\"", DOCUMENTS, "규칙"))
    with cloud._transaction(scope_of(ctx)) as db:
        places = {row[0]: {"가": row[1], "나": ONTOLOGY if row[1] == DOCUMENTS else DOCUMENTS} for row in db.execute(
            "SELECT round,side_a FROM answer_comparison_results WHERE run_id=%s AND case_id='A1'", (run,)).fetchall()}
    first = store.mark(ctx, run, "A1", 1, right_for(places[1], ONTOLOGY), "메모")
    assert first["revealed"] is False and "arms" not in first  # 둘째 회차를 판정하기 전에는 첫 회차도 밝히지 않는다
    assert all(DOCUMENTS not in json.dumps(part, ensure_ascii=False) for part in (store.export(ctx, run)["pairs"], store.read_run(ctx, run)["summary"]["cases"]))
    second = store.mark(ctx, run, "A1", 2, right_for(places[2], ONTOLOGY), "")
    assert second["revealed"] and second["side_arms"] == places[2] and second["result"] == "improved" and second["unblinded"] is False
    again = store.mark(ctx, run, "A1", 2, {"가": ALL, "나": ALL}, "고침")
    assert again["unblinded"] is True and again["result"] == "both_right"
    summary = store.read_run(ctx, run)["summary"]
    group = next(row for row in summary["groups"] if row["group"] == "가능")
    assert (group["cases"], group["improved"], group["ungraded"]) == (2, 1, 1) and summary["unblinded"] == 1  # 두 회차를 한 사례로 센다


def test_fixed_notices_and_rule_evidence_are_hidden_until_judged(world):
    store, cloud, ctx, set_id = world

    def arms(name):
        if name == DOCUMENTS:
            return arm(name)
        return arm(name, answer=MISSING_PREFIX + "\n- 나이", calls=(), cited=(f"승인 규칙 판정: 이름\n질문에서 확인한 내용: 값\n{JUDGMENT_GUIDE}",), sources=(("규칙 판정 · 기준", 1),))
    run = begin(store, ctx, set_id)
    work(cloud, arms=arms)
    seen = store.pair(ctx, run, "A1", 1)
    assert seen["status"] == "not_comparable" and "한쪽이 모델 없이 정해진 안내로 답함" in seen["reasons"]  # 모델 확인 실패와 나눈다
    with cloud._transaction(scope_of(ctx)) as db:
        assert db.execute("SELECT bool_and(guessable) FROM answer_comparison_results WHERE run_id=%s", (run,)).fetchone()[0]
    assert code(lambda: store.mark(ctx, run, "A1", 1, {"가": ALL, "나": ALL}, "")) == "COMPARISON_STATE_INVALID"
    assert code(lambda: store.resume(ctx, run, retry=True)) == "COMPARISON_NOTHING_TO_RETRY"


def test_only_one_runs_at_a_time_and_the_same_key_starts_once(world):
    store, cloud, ctx, set_id = world
    key = "again" * 4
    run = begin(store, ctx, set_id, key=key)
    assert begin(store, ctx, set_id, key=key) == run
    assert code(lambda: begin(store, ctx, set_id)) == "COMPARISON_BUSY"
    other = ComparisonContext(ctx.tenant_id + "x", "ws", "admin")
    theirs = store.save_set(other, name="다른 조직", package=PACKAGE, cases=CASES, key="k" * 16)["set_id"]
    assert code(lambda: begin(store, other, theirs)) == "COMPARISON_BUSY"  # 다른 조직의 것이 돌아도 시작하지 않는다
    assert store.stop(ctx, run)["state"] == "stopped" and work(cloud) is None


def test_a_dead_worker_is_taken_over_without_saving_twice(world):
    store, cloud, ctx, set_id = world
    run = begin(store, ctx, set_id)
    old = AnswerComparisonQueue(cloud, "w1")
    job = old.claim()
    assert old.claim() is None
    pair = Compared(Case("A1", "가능", "질문 1"), {DOCUMENTS: arm(DOCUMENTS), ONTOLOGY: arm(ONTOLOGY)}, "comparable")
    assert old.save(job, 1, pair, DOCUMENTS, ED) and old.save(job, 1, pair, DOCUMENTS, ED)
    old.release_own()
    runner = work(cloud)
    assert {question for question, _ in runner.asked} == {"질문 2", "질문 3"}
    assert old.save(job, 1, pair, DOCUMENTS, ED) is False and old.beat(job) is None and old.charge(job) == "LOST"  # 옛 프로세스는 아무것도 바꾸지 못한다
    assert store.read_run(ctx, run)["state"] == "done"


def test_a_run_that_never_moves_ends(world):
    store, cloud, ctx, set_id = world
    run = begin(store, ctx, set_id)
    queue = AnswerComparisonQueue(cloud, "w1")
    for _ in range(4):
        assert queue.claim() is not None
        queue.release_own()
    assert queue.claim() is None and (store.read_run(ctx, run)["state"], store.read_run(ctx, run)["reason"]) == ("failed", "NO_PROGRESS")


def test_stopping_and_the_call_limit_end_the_run_between_calls(world):
    store, cloud, ctx, set_id = world
    run = begin(store, ctx, set_id, limit=3)
    work(cloud)
    at = store.read_run(ctx, run)
    assert (at["state"], at["reason"], at["calls"], at["done"]) == ("failed", "CALL_LIMIT", 3, 1)
    assert code(lambda: store.resume(ctx, run, call_limit=3)) == "COMPARISON_LIMIT_INVALID"
    assert store.resume(ctx, run, call_limit=20)["state"] == "queued"
    job = AnswerComparisonQueue(cloud, "w1").claim()
    assert store.stop(ctx, run)["state"] == "stopping"
    queue = AnswerComparisonQueue(cloud, "w1")
    assert queue.beat(job) == "stopping" and queue.charge(job) == "STOPPED"
    queue.finish(job, "failed", "MODEL_CHANGED")
    assert (store.read_run(ctx, run)["state"], store.read_run(ctx, run)["reason"]) == ("stopped", None)


def test_repeated_failures_end_the_run_and_only_those_are_run_again(world):
    store, cloud, ctx, _ = world
    cases = [{**CASES[0], "id": f"B{n}"} for n in range(7)]
    set_id = store.save_set(ctx, name="긴 세트", package=PACKAGE, cases=cases, key="q" * 16)["set_id"]
    run = begin(store, ctx, set_id)
    work(cloud, arms=lambda name: arm(name, error="MCP_TIMEOUT"))
    at = store.read_run(ctx, run)
    assert (at["state"], at["reason"], at["done"], at["summary"]["retryable"]) == ("failed", "REPEATED_FAILURE", 5, 5)
    store.resume(ctx, run, retry=True)
    work(cloud)
    at = store.read_run(ctx, run)
    assert (at["state"], at["done"], at["summary"]["retryable"]) == ("done", 7, 0)


@pytest.mark.parametrize("options,reason", [({"blocked": "EGRESS_NOT_ALLOWED"}, "EGRESS_NOT_ALLOWED"), ({"model": ("c", "other")}, "MODEL_CHANGED"), ({"model": None}, "MODEL_UNAVAILABLE")])
def test_what_cannot_go_on_says_why(world, options, reason):
    store, cloud, ctx, set_id = world
    run = begin(store, ctx, set_id)
    runner = work(cloud, **options)
    assert not runner.asked and (store.read_run(ctx, run)["state"], store.read_run(ctx, run)["reason"]) == ("failed", reason)


def test_sets_keep_their_old_version_and_runs_are_compared_by_case(world):
    store, cloud, ctx, set_id = world
    before = begin(store, ctx, set_id)
    work(cloud)
    changed = [CASES[0], {**CASES[1], "answer": "바뀐 정답"}, {**CASES[2], "id": "A9"}]
    assert code(lambda: store.save_set(ctx, name="세트", package=PACKAGE, cases=changed, set_id=set_id, version=7)) == "COMPARISON_VERSION_CONFLICT"
    assert store.save_set(ctx, name="세트", package=PACKAGE, cases=changed, set_id=set_id, version=1)["version"] == 2
    assert store.pair(ctx, before, "A2", 1)["answer"] == "비밀정답2"  # 앞 실행은 그때의 정답으로 판정한다
    after = begin(store, ctx, set_id)
    work(cloud)
    found = store.changes(ctx, after, before)
    assert found["same_package"] is True
    assert [(row["case_id"], row["changed_case"]) for row in found["rows"]] == [("A1", False), ("A2", True)] and (found["added"], found["removed"]) == (["A9"], ["A3"]) and found["same_model"]
    store.delete_set(ctx, set_id)
    assert set_id not in [row["set_id"] for row in store.sets(ctx)] and store.pair(ctx, after, "A1", 1)["answer"] == "비밀정답1"


def test_the_database_itself_keeps_others_out(world):
    store, cloud, ctx, set_id = world
    run = begin(store, ctx, set_id)
    work(cloud)
    store.mark(ctx, run, "A1", 1, {"가": ALL, "나": ALL}, "")
    tables = ("sets", "runs", "results", "marks")

    def counts(tenant, capability, workspace="ws"):
        with psycopg.connect(DSN) as raw:
            raw.execute("SELECT set_config('app.tenant_id',%s,false),set_config('app.workspace_id',%s,false),set_config('app.capability',%s,false)", (tenant, workspace, capability))
            return [raw.execute(f"SELECT count(*) FROM answer_comparison_{name}").fetchone()[0] for name in tables]
    assert counts(ctx.tenant_id, ADMIN)[1:] == [1, 3, 1]
    assert counts(ctx.tenant_id, "notebook.read") == counts("other", ADMIN) == counts(ctx.tenant_id, ADMIN, "other") == [0, 0, 0, 0]
    worker = counts("system", WORKER, "system")
    assert worker[0] == worker[3] == 0 and worker[1] >= 1  # 작업자는 정답과 판정을 볼 수 없다
    for statement in ("UPDATE answer_comparison_marks SET note='x'", "DELETE FROM answer_comparison_marks", "UPDATE answer_comparison_results SET side_a='documents'", "UPDATE answer_comparison_sets SET name='x'"):
        with pytest.raises(CloudDatabaseError) as caught, cloud._transaction(scope_of(ctx)) as db:
            db.execute(statement)
        assert caught.value.code == "DATABASE_ACCESS_DENIED"
    store.delete_run(ctx, run)
    assert counts(ctx.tenant_id, ADMIN)[1:] == [0, 0, 0]


def test_a_round_that_cannot_be_compared_says_nothing_before_the_others_are_judged(world):
    store, cloud, ctx, set_id = world
    run, turns = begin(store, ctx, set_id, rounds=2), []

    def arms(name):
        turns.append(name)
        return arm(name, answer=f"{name}의 답", calls=()) if len(turns) <= 6 else arm(name)  # 첫 회차만 모델을 부르지 않았다
    work(cloud, arms=arms)
    hidden = store.pair(ctx, run, "A1", 1)
    text = json.dumps([hidden, store.pair(ctx, run, "A1", 2), store.export(ctx, run)["pairs"], store.read_run(ctx, run)["summary"]["cases"]], ensure_ascii=False)
    assert hidden["status"] == "not_comparable" and hidden["reasons"] and not any(word in text for word in ("arms", "first_arm", "seconds", "tools", "의 답", f'"{DOCUMENTS}"', f'"{ONTOLOGY}"'))
    store.mark(ctx, run, "A1", 2, {"가": ALL, "나": ALL}, "")
    assert store.pair(ctx, run, "A1", 1)["arms"][DOCUMENTS]["answer"] == "documents의 답"


def test_judging_after_seeing_the_arms_is_remembered_across_a_retry(world):
    store, cloud, ctx, set_id = world
    run = begin(store, ctx, set_id)
    work(cloud, arms=lambda name: arm(name, error="MCP_TIMEOUT"))
    assert "arms" in store.pair(ctx, run, "A1", 1)  # 재지 못한 답을 갈래와 함께 보았다
    store.resume(ctx, run, retry=True)
    work(cloud)
    assert "arms" not in store.pair(ctx, run, "A1", 1)
    store.mark(ctx, run, "A1", 1, {"가": ALL, "나": ALL}, "")
    store.mark(ctx, run, "A2", 1, {"가": ALL, "나": ALL}, "")
    summary = store.read_run(ctx, run)["summary"]
    assert (summary["unblinded"], summary["blind"]) == (1, 1)


def test_results_seen_while_stopped_are_remembered_after_going_on(world):
    """멈춘 동안 요약에 「나아짐」이 나오면 자기가 준 점수로 갈래를 안다. 이어 돌린 뒤의 판정은 가린 판정이 아니다."""
    store, cloud, ctx, set_id = world
    run = begin(store, ctx, set_id, rounds=2)
    queue = AnswerComparisonQueue(cloud, "w1")
    job = queue.claim()
    made = {DOCUMENTS: arm(DOCUMENTS), ONTOLOGY: arm(ONTOLOGY)}
    for row in CASES[:2]:
        assert queue.save(job, 1, Compared(Case(row["id"], row["group"], row["question"]), made, "comparable"), DOCUMENTS, ED)
    store.mark(ctx, run, CASES[0]["id"], 1, {"가": {**ALL, "content": "wrong"}, "나": ALL}, "")
    queue.release_own()
    store.stop(ctx, run)
    assert store.read_run(ctx, run)["summary"]["cases"][0]["status"] == "improved"
    store.resume(ctx, run)
    work(cloud)
    for case in (CASES[0]["id"], CASES[1]["id"]):
        for number in (1, 2):
            store.mark(ctx, run, case, number, {"가": ALL, "나": ALL}, "")
    summary = store.read_run(ctx, run)["summary"]
    assert (summary["unblinded"], summary["blind"]) == (2, 2)  # 판정하지 않았던 둘째 사례는 결과가 나온 적이 없다


def test_pressing_save_again_does_not_count_as_a_change(world):
    store, cloud, ctx, set_id = world
    run = begin(store, ctx, set_id)
    work(cloud)
    for _ in range(2):
        assert store.mark(ctx, run, "A1", 1, {"가": ALL, "나": ALL}, " 메모 ")["unblinded"] is False
    with cloud._transaction(scope_of(ctx)) as db:
        assert db.execute("SELECT count(*) FROM answer_comparison_marks WHERE run_id=%s", (run,)).fetchone()[0] == 1
    assert store.mark(ctx, run, "A1", 1, {"가": ALL, "나": ALL}, "다른 메모")["unblinded"] is True


def test_the_same_key_with_other_contents_is_refused(world):
    store, cloud, ctx, set_id = world
    assert store.save_set(ctx, name="세트", package=PACKAGE, cases=CASES, key="k" * 16)["set_id"] == set_id
    assert code(lambda: store.save_set(ctx, name="고친 이름", package=PACKAGE, cases=CASES, key="k" * 16)) == "COMPARISON_REQUEST_REUSED"
    assert store.save_set(ctx, name="세트", package={**PACKAGE, **{name: "바뀐 이름" for name in PACKAGE if name.endswith("name")}}, cases=CASES, key="k" * 16)["set_id"] == set_id
    begin(store, ctx, set_id, limit=30, key="same" * 4)
    if MODEL["mode"] == "default":  # 그사이 기본 모델이 바뀌어도 같은 요청이다
        store.start(ctx, key="same" * 4, set_id=set_id, model={**MODEL, "model_id": "새 기본"}, rounds=1, call_limit=30)
    assert code(lambda: begin(store, ctx, set_id, limit=40, key="same" * 4)) == "COMPARISON_REQUEST_REUSED"
    assert code(lambda: begin(store, ctx, set_id, rounds=2, limit=30, key="same" * 4)) == "COMPARISON_REQUEST_REUSED"


def test_the_download_has_no_answer_sheet(world):
    store, cloud, ctx, set_id = world
    run = begin(store, ctx, set_id)
    work(cloud)
    store.mark(ctx, run, "A1", 1, {"가": ALL, "나": ALL}, "")
    assert "비밀" not in json.dumps(store.export(ctx, run), ensure_ascii=False)


def test_a_run_with_nothing_left_is_done_without_asking_again(world):
    store, cloud, ctx, set_id = world
    run = begin(store, ctx, set_id)
    queue = AnswerComparisonQueue(cloud, "w1")
    job = queue.claim()
    for row in CASES:
        assert queue.save(job, 1, Compared(Case(row["id"], row["group"], row["question"]), {DOCUMENTS: arm(DOCUMENTS), ONTOLOGY: arm(ONTOLOGY)}, "comparable"), DOCUMENTS, ED)
    queue.release_own()  # 마지막 쌍을 적고 죽었다
    AnswerComparisonWorker(AnswerComparisonQueue(cloud, "w1"), None, lambda _job: False, threading.Event()).run_once()
    assert store.read_run(ctx, run)["state"] == "done"
