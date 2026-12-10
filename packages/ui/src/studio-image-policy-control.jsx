"use client";

import { useEffect, useState } from "react";
import { InfoTip } from "./info-tip.jsx";

async function call(method, body) {
  const response = await fetch("/bff/api/admin/studio-image-policy", {
    method, credentials: "same-origin",
    headers: body === undefined ? {} : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) throw new Error("STUDIO_IMAGE_POLICY_UNAVAILABLE");
  const value = (await response.json())?.data?.max_images;
  if (!Number.isInteger(value)) throw new Error("STUDIO_IMAGE_POLICY_INVALID");
  return value;
}

// 시스템 관리자 화면의 「그림 상한(조직 최대)」. 설명은 ⓘ 풍선, 상태는 짧은 말.
export function StudioImagePolicyControl() {
  const [saved, setSaved] = useState(null);
  const [draft, setDraft] = useState("");
  const [status, setStatus] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let active = true;
    call("GET").then((value) => { if (active) { setSaved(value); setDraft(String(value)); } })
      .catch(() => { if (active) setStatus("불러오지 못함"); });
    return () => { active = false; };
  }, []);

  const count = Number(draft);
  const valid = Number.isInteger(count) && count >= 1 && count <= 200;
  async function save() {
    if (busy || !valid) return;
    setBusy(true); setStatus("저장 중");
    try { const value = await call("PATCH", { max_images: count }); setSaved(value); setDraft(String(value)); setStatus("저장됨"); }
    catch { setStatus("저장하지 못함"); }
    finally { setBusy(false); }
  }

  return <span className="studio-image-policy-control">
    <label>그림 상한(조직 최대)
      <input type="number" aria-label="그림 상한(조직 최대)" min={1} max={200} step={1} value={draft}
        disabled={saved === null || busy} onChange={(change) => setDraft(change.target.value)} />
    </label>
    <InfoTip label="그림 상한(조직 최대)">사용자가 한 번에 그릴 그림 수의 조직 최대입니다. 1에서 200까지입니다.</InfoTip>
    <button className="secondary-button" type="button" onClick={save} disabled={busy || saved === null || !valid || count === saved}>상한 저장</button>
    <span role="status" aria-live="polite">{status}</span>
  </span>;
}
