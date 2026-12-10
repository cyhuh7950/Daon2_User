"use client";

import { useEffect, useState } from "react";
import { InfoTip } from "@daon2-user/ui/info-tip";
import { getStudioImagePreference, saveStudioImagePreference } from "../lib/studio-image-preference-api.js";

const ON_FAILURE_LABELS = { skip: "그림 없이 완성", stop: "실패로 멈춤" };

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

  async function save(next) {
    if (busy) return;
    setBusy(true); setStatus("저장 중");
    try {
      const saved = await saveStudioImagePreference(next);
      setValue(saved); setCountDraft(String(saved.max_images)); setStatus("저장됨");
    } catch (error) {
      setCountDraft(String(value.max_images));
      setStatus(error?.code === "STUDIO_IMAGE_LIMIT_EXCEEDED" ? "조직 최대 초과" : "저장하지 못함");
    } finally { setBusy(false); }
  }

  function commitCount() {
    if (!value) return;
    const count = Number(countDraft);
    if (!Number.isInteger(count) || count < 1 || count > value.org_max) { setCountDraft(String(value.max_images)); setStatus("범위 밖"); return; }
    if (count !== value.max_images) void save({ ...value, max_images: count });
  }

  const disabled = busy || value === null;
  return <fieldset className="studio-image-preferences" disabled={disabled} aria-describedby="studio-image-status">
    <legend>그림</legend>
    <div className="studio-image-preference-row">
      <label>그림 실패 시
        <select aria-label="그림 실패 시" value={value?.on_failure ?? "skip"} onChange={(change) => { void save({ ...value, on_failure: change.target.value }); }}>
          {Object.entries(ON_FAILURE_LABELS).map(([code, label]) => <option key={code} value={code}>{label}</option>)}
        </select>
      </label>
    </div>
    <div className="studio-image-preference-row">
      <label><input type="checkbox" checked={value?.inspect ?? true} onChange={(change) => { void save({ ...value, inspect: change.target.checked }); }} />그림 검사 {value?.inspect === false ? "끔" : "켬"}</label>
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
