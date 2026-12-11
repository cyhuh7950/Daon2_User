"""목표 사양 견본(slides_basic_visuals_target.json)이 스튜디오 렌더러로 넘침 없이 그려지는지 본다."""
import json
from pathlib import Path

from daon2_user_api.studio_slide_render import deck_pptx

TARGET = json.loads((Path(__file__).parent / "fixtures" / "slides_basic_visuals_target.json").read_text(encoding="utf-8"))


def test_목표_사양_견본은_넘침없이_그려진다():
    data, overflow = deck_pptx(TARGET)
    assert data[:2] == b"PK"
    assert overflow == []
    assert [s["visual"] for s in TARGET["slides"]] == ["kpi", "icon_rows", "cycle", "funnel"]
