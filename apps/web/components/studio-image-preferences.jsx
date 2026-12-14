"use client";

import { useEffect, useState } from "react";
import { InfoTip } from "@daon2-user/ui/info-tip";
import { getStudioImagePreference, saveStudioImagePreference } from "../lib/studio-image-preference-api.js";

const ON_FAILURE_LABELS = { skip: "그림 없이 완성", stop: "실패로 멈춤" };
const EXPRESSION_LABELS = { basic: "기본형", editable: "기본형 + 그림" };
const NO_MODEL = "그림 모델 없음";
const ERROR_LABELS = { STUDIO_IMAGE_LIMIT_EXCEEDED: "조직 최대 초과", STUDIO_IMAGE_MODEL_INVALID: NO_MODEL };
// 그림 모델 선택값. 빈 값은 Workspace 기본 모델이다.
const modelKey = (model) => (model ? JSON.stringify([model.connection_id, model.model_id]) : "");

// 사용자 「설정」의 「그림」 묶음. 설명은 ⓘ 풍선 도움말에 두고 상태는 짧은 말로만 보인다.
export function StudioImagePreferences() {
  const [value, setValue] = useState(null);
  const [countDraft, setCountDraft] = useState("");
  const [status, setStatus] = useState("불러오는 중");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let active = true;
    void getStudioImagePreference().then((saved) => {
      if (!active) return;
      setValue(saved); setCountDraft(String(saved.max_images)); setStatus("");
    }).catch(() => { if (active) setStatus("불러오지 못함"); });
    return () => { active = false; };
  }, []);

  // change: 이번에 바꾼 값만. 표현·그림 모델은 바꿀 때만 서버에 보낸다.
  async function save(change) {
    if (busy) return;
    setBusy(true); setStatus("저장 중");
    try {
      const saved = await saveStudioImagePreference({ on_failure: value.on_failure, inspect: value.inspect, max_images: value.max_images, ...change });
      setValue(saved); setCountDraft(String(saved.max_images)); setStatus("저장됨");
    } catch (error) {
      setCountDraft(String(value.max_images));
      setStatus(ERROR_LABELS[error?.code] ?? "저장하지 못함");
    } finally { setBusy(false); }
  }

  function commitCount() {
    if (!value) return;
    const count = Number(countDraft);
    if (!Number.isInteger(count) || count < 1 || count > value.org_max) { setCountDraft(String(value.max_images)); setStatus("범위 밖"); return; }
    if (count !== value.max_images) void save({ max_images: count });
  }

  const disabled = busy || value === null;
  const models = value?.image_models ?? [];
  const noModels = value !== null && models.length === 0;
  const chosen = modelKey(value?.image_model);
  // 저장한 모델의 연결이 끊겼으면 다른 모델로 바꾸지 않고 「그림 모델 없음」으로 보인다.
  const chosenMissing = chosen !== "" && !models.some((model) => modelKey(model) === chosen);
  return <fieldset className="studio-image-preferences" disabled={disabled} aria-describedby="studio-image-status">
    <legend>그림</legend>
    <div className="studio-image-preference-row">
      <label>표현
        <select aria-label="표현" value={value?.expression ?? "basic"} onChange={(change) => { void save({ expression: change.target.value }); }}>
          {Object.entries(EXPRESSION_LABELS).map(([code, label]) => <option key={code} value={code} disabled={code === "editable" && noModels}>{label}</option>)}
        </select>
      </label>
      <InfoTip label="표현">기본형 + 그림은 그림 모델 호출 비용이 듭니다</InfoTip>
    </div>
    <div className="studio-image-preference-row">
      <label>그림 모델
        <select aria-label="그림 모델" value={chosen} disabled={value?.expression !== "editable"}
          onChange={(change) => { void save({ image_model: models.find((model) => modelKey(model) === change.target.value) ?? null }); }}>
          <option value="">Workspace 기본 모델</option>
          {chosenMissing && <option value={chosen} disabled>{NO_MODEL}</option>}
          {models.map((model) => <option key={modelKey(model)} value={modelKey(model)}>{model.label}</option>)}
        </select>
      </label>
      {noModels && <span className="studio-image-preference-status">{NO_MODEL}</span>}
      <InfoTip label="그림 모델">{noModels ? "LLM 설정에서 이미지 생성 모델을 연결해야 합니다" : "LLM 설정에서 연결한 이미지 생성 모델입니다. 「기본형 + 그림」일 때 고를 수 있습니다."}</InfoTip>
    </div>
    <div className="studio-image-preference-row">
      <label>그림 실패 시
        <select aria-label="그림 실패 시" value={value?.on_failure ?? "skip"} onChange={(change) => { void save({ on_failure: change.target.value }); }}>
          {Object.entries(ON_FAILURE_LABELS).map(([code, label]) => <option key={code} value={code}>{label}</option>)}
        </select>
      </label>
    </div>
    <div className="studio-image-preference-row">
      <label><input type="checkbox" checked={value?.inspect ?? true} onChange={(change) => { void save({ inspect: change.target.checked }); }} />그림 검사 {value?.inspect === false ? "끔" : "켬"}</label>
      <InfoTip label="그림 검사">검사할 때마다 호출 비용이 듭니다.</InfoTip>
    </div>
    <div className="studio-image-preference-row">
      <label>한 번에 그릴 그림 상한
        <input type="number" inputMode="numeric" min={1} max={value?.org_max ?? 200} step={1} value={countDraft}
          onChange={(change) => setCountDraft(change.target.value)} onBlur={commitCount}
          onKeyDown={(press) => { if (press.key === "Enter") commitCount(); }} />
      </label>
      <InfoTip label="한 번에 그릴 그림 상한">조직 최대 {value?.org_max ?? "-"}장</InfoTip>
    </div>
    <span id="studio-image-status" className="studio-image-preference-status" role="status" aria-live="polite">{status}</span>
  </fieldset>;
}
