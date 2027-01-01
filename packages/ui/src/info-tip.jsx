"use client";

import { useCallback, useEffect, useId, useRef, useState } from "react";
import "./info-tip.css";

// ⓘ 풍선 도움말(PMO 디자인 표준 §8·§8.1). 설명문은 화면 본문에 두지 않고 여기로 옮긴다.
// PC는 마우스를 올리거나 키보드로 초점을 주면, 터치 기기는 누르면 보인다. Esc·바깥 누름·초점 이동으로 닫힌다.
// - 라벨 안에 넣어도 입력칸의 짝을 빼앗지 않도록 <button>이 아닌 role="button" span으로 만든다(라벨은 button을 짝으로 삼는다).
// - 스크롤 칸 안에서 잘리지 않도록 풍선은 화면 기준(fixed)으로 띄우고 화면 안으로 맞춘다.
// - 풍선 글은 늘 문서에 있어(보이지만 않음) 화면 읽기 프로그램이 aria-describedby로 읽는다.
export function InfoTip({ label, children, className = "" }) {
  const [open, setOpen] = useState(false);
  const [position, setPosition] = useState(null);
  const id = useId();
  const rootRef = useRef(null);
  const buttonRef = useRef(null);
  // 누르기 시작할 때 열려 있었는지. 누르면 초점이 먼저 풍선을 열므로, 뒤따르는 click은 이 값으로 여닫는다.
  const openAtPressRef = useRef(null);

  const place = useCallback(() => {
    const rect = buttonRef.current?.getBoundingClientRect?.();
    if (!rect || typeof window === "undefined") return;
    const width = Math.min(320, window.innerWidth * 0.8);
    const left = Math.max(8, Math.min(rect.left + rect.width / 2 - width / 2, window.innerWidth - width - 8));
    const below = rect.bottom + 6;
    const top = below + 120 > window.innerHeight && rect.top > 140 ? Math.max(8, rect.top - 6 - 120) : below;
    setPosition({ top, left, width });
  }, []);

  const show = useCallback(() => { place(); setOpen(true); }, [place]);

  useEffect(() => {
    if (!open) return undefined;
    const close = (event) => { if (!rootRef.current?.contains(event.target)) setOpen(false); };
    const escape = (event) => { if (event.key === "Escape") setOpen(false); };
    const reposition = () => place();
    document.addEventListener("pointerdown", close);
    document.addEventListener("keydown", escape);
    window.addEventListener("scroll", reposition, true);
    window.addEventListener("resize", reposition);
    return () => {
      document.removeEventListener("pointerdown", close);
      document.removeEventListener("keydown", escape);
      window.removeEventListener("scroll", reposition, true);
      window.removeEventListener("resize", reposition);
    };
  }, [open, place]);

  const toggle = (event, wasOpen = open) => { event.preventDefault(); event.stopPropagation(); if (wasOpen) setOpen(false); else show(); };
  const press = (event) => { const wasOpen = openAtPressRef.current ?? open; openAtPressRef.current = null; toggle(event, wasOpen); };

  return (
    <span ref={rootRef} className={`info-tip${className ? ` ${className}` : ""}`} data-open={open ? "true" : "false"}
      onPointerEnter={(event) => { if (event.pointerType === "mouse") show(); }}
      onPointerLeave={(event) => { if (event.pointerType === "mouse") setOpen(false); }}>
      <span ref={buttonRef} role="button" tabIndex={0} className="info-tip-button" aria-label={`${label} 도움말`}
        aria-describedby={id} aria-expanded={open}
        onPointerDown={() => { openAtPressRef.current = open; }} onPointerCancel={() => { openAtPressRef.current = null; }} onClick={press}
        onKeyDown={(event) => {
          if (event.key === "Enter" || event.key === " ") toggle(event);
          else if (event.key === "Escape" && open) event.preventDefault(); // 풍선만 닫고 둘러싼 창은 둔다
        }}
        onFocus={show} onBlur={() => setOpen(false)}>ⓘ</span>
      <span role="tooltip" id={id} className="info-tip-bubble"
        style={position ? { top: `${position.top}px`, left: `${position.left}px`, maxWidth: `${position.width}px` } : undefined}>{children}</span>
    </span>
  );
}
