"""모델이 소스의 기관 이름을 잘못 옮긴 것을 소스의 이름으로 바로잡는다(2026-12-15 실제 화면: 새솔복지공단 → 새솔시설공단)."""
from types import SimpleNamespace

import pytest

from daon2_user_api.studio_audio import AudioOverviewGenerator
from daon2_user_api.studio_context_builder import ContextPack, Passage
from daon2_user_api.studio_generators import QuizGenerator, SlidesGenerator
from daon2_user_api.studio_names import source_names
from daon2_user_api.studio_video import VideoOverviewGenerator
from test_studio_v2_generation import gen_ctx

SOURCE = ("새솔복지공단은 지사 14곳에서 민원을 받는다. 한빛시민재단의 상담 기록을 옮긴다. "
          "한국지능정보사회진흥원이 과제를 맡는다. 한국도로공단과 서울복지재단, 사회공헌재단이 함께한다.")


def pack(text=SOURCE):
    return ContextPack((Passage("S1", "sv-1", "src-1", "a.txt", None, "page", "1", None, text),), False, 1)


def fixed(text, source=SOURCE, said=""):
    return source_names({"slides": [{"headline": text, "items": [{"title": text, "value": None}], "refs": ["S1"]}]}, pack(source), said)["slides"][0]


@pytest.mark.parametrize("wrong,right", [
    ("새솔시설공단 지사 14곳", "새솔복지공단 지사 14곳"),
    ("새솔시설공단은 맡고, 새솔시설공단의 일을 새솔시설공단에서 한다.", "새솔복지공단은 맡고, 새솔복지공단의 일을 새솔복지공단에서 한다."),
    ("한빛시립재단과 「새솔교육공단」", "한빛시민재단과 「새솔복지공단」"),
    ("한국지능정보정보사회진흥원이 추진합니다.", "한국지능정보사회진흥원이 추진합니다."),
])
def test_잘못_옮긴_이름을_소스의_이름으로_바꾼다(wrong, right):
    row = fixed(wrong)
    assert row["headline"] == right and row["items"][0] == {"title": right, "value": None} and row["refs"] == ["S1"]


@pytest.mark.parametrize("text", [
    "새솔복지공단과 한빛시민재단", "새솔공단", "새솔복지재단", "한솔복지공단",  # 바른 이름, 줄인 이름, 다른 종류, 다른 앞말
    "한국전력공단", "서울문화재단", "사회복지재단", "한국지능정보진흥원",  # 흔한 앞말은 실제로 다른 기관일 수 있다
    "새솔시설공단지 앞", "품질 관리와 보안",
])
def test_다른_기관일_수_있으면_그대로_둔다(text):
    assert fixed(text)["headline"] == text


def test_앞말이_같은_이름이_소스에_둘이면_그대로_둔다():
    assert fixed("새솔시설공단", SOURCE + " 새솔교육공단도 있다.")["headline"] == "새솔시설공단"


def test_앞말이_소스에서_따로도_쓰이면_그대로_둔다():
    assert fixed("나눔복지재단", "나눔교육재단은 나눔 행사를 연다.")["headline"] == "나눔복지재단"


@pytest.mark.parametrize("source,text", [
    ("새솔복지공단과 시설공단은 2026년 1월 통합한다.", "새솔시설공단 인력은 통합 법인으로 옮긴다"),
    ("새솔복지공단(옛 시설공단)은 2024년 이름을 바꿨다.", "새솔시설공단에서 새솔복지공단으로 이름을 바꿨다"),
    ("달성문화재단은 축제를, 복지 재단은 돌봄을 맡는다.", "달성복지재단은 돌봄을 맡는다"),
    ("새솔복지공단이 주관한다. 복지·시설·교육공단 3곳이 참여한다.", "새솔시설공단이 참여한다"), ("담양문화재단이 맡는다.", "담양복지재단"),
    ("삼성문화재단이 후원한다.", "삼성복지재단"), ("생명공학연구원이 맡는다.", "생명과학연구원"), ("김민수연구원이 발표한다.", "김민지연구원"),
])
def test_소스가_앞말을_줄여_쓴_기관과_실제로_있는_다른_기관은_그대로_둔다(source, text):
    assert fixed(text, source)["headline"] == text


def test_파일_이름에_앞말만_있어도_고친다():
    named = ContextPack((Passage("S1", "sv-1", "src-1", "새솔_제안요청서.pdf", None, "page", "1", None, SOURCE),), False, 1)
    assert source_names({"title": "새솔시설공단"}, named) == {"title": "새솔복지공단"}


def test_파일_이름에_있는_기관은_그대로_둔다():
    named = ContextPack((Passage("S1", "sv-1", "src-1", "새솔시설공단_협약서.pdf", None, "page", "1", None, SOURCE),), False, 1)
    assert source_names({"title": "새솔시설공단"}, named) == {"title": "새솔시설공단"}


def test_소스나_사용자_지시에_있는_이름은_그대로_둔다():
    assert fixed("새솔시설공단", SOURCE + " 새솔 시설공단에 넘긴다.")["headline"] == "새솔시설공단"
    assert fixed("새솔시설공단", said="제목은 새솔시설공단으로 한다")["headline"] == "새솔시설공단"


@pytest.mark.parametrize("kind,changed", [(SlidesGenerator, True), (VideoOverviewGenerator, True), (AudioOverviewGenerator, True),
                                          (QuizGenerator, False)])  # 퀴즈의 틀린 보기는 일부러 다르게 쓴 이름일 수 있다
def test_슬라이드_동영상_음성의_모델_답에만_쓴다(kind, changed):
    generator = kind.__new__(kind)
    generator._llm = SimpleNamespace(generate=lambda *a, **k: SimpleNamespace(data={"title": "새솔시설공단"}))
    data = generator._ask(gen_ctx("slides")[0], "만드세요", {}, pack(), tokens=10)
    assert data["title"] == ("새솔복지공단" if changed else "새솔시설공단")
