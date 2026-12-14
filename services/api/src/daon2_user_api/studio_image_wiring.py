"""스튜디오 삽화 서비스·설정 저장소 조립(API와 워커가 같은 방식으로 쓴다)."""

from __future__ import annotations

from typing import Any


def build_studio_image(cloud_store: Any, resolver: Any, egress_policy_service: Any = None) -> tuple[Any, Any]:
    """(이미지 서비스, 그림 설정 저장소). 저장소가 없으면 (None, None).

    이미지 서비스는 모델 해석기가 있거나 시험용 가짜(DAON_STUDIO_FAKE_IMAGE=1)가 켜진 경우에만 만든다.
    없으면 None이며, 그림을 켠 사용자의 만들기 창은 「그림 모델 없음」을 보이고 자료는 그림 없이 처리한다.
    """
    if cloud_store is None:
        return None, None
    from .studio_egress import StudioEgressGate
    from .studio_image_generation import StudioImageService, _fake_env
    from .studio_image_settings import PostgresStudioImageSettingsStore
    settings_store = PostgresStudioImageSettingsStore(cloud_store)
    if resolver is None and not _fake_env():
        return None, settings_store
    gate = StudioEgressGate(egress_policy_service) if egress_policy_service is not None else None
    return StudioImageService(resolver, gate), settings_store
