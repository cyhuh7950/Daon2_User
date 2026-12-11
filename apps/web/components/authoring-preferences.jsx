"use client";

import { useEffect, useState } from "react";
import { InfoTip } from "@daon2-user/ui/info-tip";
import { getAuthoringPreference, saveAuthoringPreference } from "../lib/authoring-preference-api.js";

const ON_MISSING_LABELS = { continue: "표시하고 계속", stop: "그 자리에서 멈춤" };

// 사용자 「설정」의 「자료 작성」 묶음. 모든 문서 작성(제안서·약관·계약서·일반 문서 등)에 같은 기준으로 쓰인다.
export function AuthoringPreferences() {
  const [value, setValue] = useState(null);
  const [status, setStatus] = useState("불러오는 중");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let active = true;
    void getAuthoringPreference().then((saved) => { if (active) { setValue(saved); setStatus(""); } })
      .catch(() => { if (active) setStatus("불러오지 못함"); });
    return () => { active = false; };
  }, []);

  async function save(next) {
    if (busy) return;
    setBusy(true); setStatus("저장 중");
    try { setValue(await saveAuthoringPreference(next)); setStatus("저장됨"); }
    catch { setStatus("저장하지 못함"); }
    finally { setBusy(false); }
  }

  return <fieldset className="studio-image-preferences" disabled={busy || value === null} aria-describedby="authoring-preference-status">
    <legend>자료 작성</legend>
    <div className="studio-image-preference-row">
      <label>근거 없을 때
        <select aria-label="근거 없을 때" value={value?.on_missing_evidence ?? "continue"} onChange={(change) => { void save({ on_missing_evidence: change.target.value }); }}>
          {Object.entries(ON_MISSING_LABELS).map(([code, label]) => <option key={code} value={code}>{label}</option>)}
        </select>
      </label>
      <InfoTip label="근거 없을 때">표시하고 계속: 그 자리에 [자료 없음]을 남기고 끝까지 쓴 뒤 확인 필요 목록에서 모아 고칩니다. 그 자리에서 멈춤: 바로 고치고 이어서 씁니다. 다음에 시작하는 작성부터 적용됩니다.</InfoTip>
    </div>
    <span id="authoring-preference-status" className="studio-image-preference-status" role="status" aria-live="polite">{status}</span>
  </fieldset>;
}
