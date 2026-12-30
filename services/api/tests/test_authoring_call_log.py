"""작성 작업의 모델 호출 기록과 동시 호출 수(WO-N17)."""
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from daon2_user_api.authoring.call_log import PARALLEL, CallLog, merged, note, total
from daon2_user_api.studio_workspace import StudioError


class Llm:
    model = "m"

    def __init__(self, error=None):
        self.error, self.now, self.most, self.lock = error, 0, 0, threading.Lock()

    def generate(self, context, prompt, cancel_check=None):
        if self.error:
            raise self.error
        with self.lock:
            self.now += 1
            self.most = max(self.most, self.now)
        time.sleep(0.02)
        with self.lock:
            self.now -= 1
        return SimpleNamespace(data={}, usage={"prompt_tokens": 10, "completion_tokens": 3})


PROMPT = SimpleNamespace(schema_name="authoring_facts")


def test_calls_tokens_and_reasons_are_kept_per_purpose():
    log, job = CallLog(Llm()), object()
    log.start(job)
    log.generate(job, PROMPT)
    log.generate(job, PROMPT)
    note(log, job, "authoring_facts", {"빠짐": 2})
    row = log.take(job)["authoring_facts"]
    assert (row["calls"], row["prompt_tokens"], row["completion_tokens"], row["reasons"]) == (2, 20, 6, {"빠짐": 2}) and log.take(job) == {}
    assert log.model == "m"


def test_a_failed_call_is_counted_and_still_raised():
    log, job = CallLog(Llm(StudioError("STUDIO_PROVIDER_UNAVAILABLE", 503))), object()
    log.start(job)
    with pytest.raises(StudioError):
        log.generate(job, PROMPT)
    assert log.take(job)["authoring_facts"]["failed"] == 1


def test_one_job_never_calls_more_than_the_limit_at_once():
    llm, job = Llm(), object()
    log = CallLog(llm)
    log.start(job)
    with ThreadPoolExecutor(12) as pool:
        list(pool.map(lambda _: log.generate(job, PROMPT), range(12)))
    assert llm.most == PARALLEL and log.take(job)["authoring_facts"]["calls"] == 12


def test_a_call_outside_a_job_works_and_records_nothing():
    log = CallLog(Llm())
    assert log.generate(object(), PROMPT).data == {} and log.peek(object()) == {}


def test_records_of_a_resumed_job_are_added():
    row = {"calls": 1, "failed": 0, "prompt_tokens": 5, "completion_tokens": 1, "seconds": 0.5, "reasons": {"빠짐": 1}}
    both = merged({"a": row}, {"a": row, "b": row})
    assert both["a"]["calls"] == 2 and both["a"]["reasons"] == {"빠짐": 2} and total(both)["calls"] == 3
