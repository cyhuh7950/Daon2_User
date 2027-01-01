"use client";

import { useEffect, useRef, useState } from "react";

import { FOCUSABLE_SELECTOR, trapModalTab } from "./workspace-interaction.js";

// 포커스가 아무 데도 없는가. 누른 단추가 사라지거나 비활성이 되면, 또는 창이 닫히면 이렇게 된다.
function focusIsNowhere(closedBox) {
  const active = globalThis.document?.activeElement;
  return !active || active === globalThis.document.body || active.isConnected === false
    || Boolean(closedBox && !closedBox.isConnected && closedBox.contains(active));
}

// 창 안에 그대로 펼치는 대화상자: 열리면 포커스를 옮겨 낭독기가 이름을 읽고, Esc로 닫고, 닫히면 열었던 자리로 돌려준다(S6-01).
export function DialogSection({ as: Box = "section", label, className, busy = false, onClose, onSubmit, children }) {
  const ref = useRef(null);
  // 안쪽 칸의 autoFocus가 먼저 포커스를 가져가므로, 열었던 자리는 그리기 전에 적어 둔다.
  const [opener] = useState(() => globalThis.document?.activeElement ?? null);
  useEffect(() => {
    const box = ref.current;
    if (!box?.contains(globalThis.document?.activeElement)) box?.focus?.();
    // 뒤쪽 화면의 잠금이 풀린 뒤에 돌려준다. 그사이 다른 칸에 입력하고 있으면 빼앗지 않는다.
    return () => queueMicrotask(() => { if (opener?.isConnected && focusIsNowhere(box)) opener.focus?.(); });
  }, [opener]);
  // 창 안에서 누른 단추가 사라지면 포커스가 창 밖으로 떨어져 Esc와 Tab이 듣지 않는다. 마지막에 이 창 안에 있었을 때만 상자로 되돌린다.
  const lastInside = useRef(true);
  useEffect(() => {
    const page = globalThis.document;
    const note = (event) => { lastInside.current = Boolean(ref.current?.contains(event.target)); };
    page?.addEventListener?.("focusin", note);
    page?.addEventListener?.("pointerdown", note);
    return () => { page?.removeEventListener?.("focusin", note); page?.removeEventListener?.("pointerdown", note); };
  }, []);
  useEffect(() => { if (lastInside.current && focusIsNowhere()) ref.current?.focus?.({ preventScroll: true }); });
  const onKeyDown = (event) => {
    const native = event.nativeEvent ?? event;
    if (native.isComposing || native.keyCode === 229) return; // 한글 조합 중의 Esc는 조합을 그만두는 것이다
    if (event.key === "Escape" && !event.defaultPrevented) {
      event.stopPropagation();
      if (!busy) onClose();
      return;
    }
    // 상자 자체에 포커스가 있을 때 뒤로 가면 마지막 칸으로 보낸다.
    const fromBox = event.shiftKey && event.target === ref.current;
    trapModalTab(ref.current, event, fromBox ? ref.current.querySelector(FOCUSABLE_SELECTOR) : undefined);
  };
  return <Box ref={ref} tabIndex={-1} className={className} role="dialog" aria-modal="true" aria-label={label} onSubmit={onSubmit} onKeyDown={onKeyDown}>{children}</Box>;
}
