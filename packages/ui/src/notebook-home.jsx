"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { focusInitialModalControl, setBackgroundInert, trapModalTab } from "./workspace-interaction.js";
import "./notebook-home.css";
import { InfoTip } from "./info-tip.jsx";
import { StudioIcon } from "./studio-icon.js";
import { DialogSection } from "./dialog-section.jsx";

const STATUS_LABEL = Object.freeze({ empty: "비어 있음", active: "작업 중", attention: "확인 필요" });
const SAFE_CREATE_ERRORS = new Set([
  "NOTEBOOK_UNAVAILABLE", "NOTEBOOK_TITLE_INVALID", "IDEMPOTENCY_KEY_REUSED",
  "LICENSE_REQUIRED", "LICENSE_EXPIRED", "LICENSE_RESOURCE_LIMIT_REACHED",
  "AUTHENTICATION_REQUIRED", "FORBIDDEN", "RESOURCE_UNAVAILABLE", "INVALID_REQUEST",
  "INTERNAL_ERROR", "NOTEBOOK_RESPONSE_INVALID", "SESSION_RESPONSE_INVALID",
]);
const safeCreateError = (value) => SAFE_CREATE_ERRORS.has(value)
  || (typeof value === "string" && /^(?:BFF|NOTEBOOK|LICENSE|AUTHENTICATION|FORBIDDEN|RESOURCE|INVALID|INTERNAL|GATEWAY|UPSTREAM|CSRF|SESSION)_[A-Z0-9_]+$/u.test(value));
const SAFE_DELETE_ERRORS = new Set(["NOTEBOOK_TITLE_CONFIRMATION_MISMATCH", "NOTEBOOK_ETAG_MISMATCH", "NOTEBOOK_DELETION_IN_PROGRESS", "DELETE_SHARED_DATA_BLOCKED", "RETENTION_HOLD"]);
const safeText = (value) => typeof value === "string" ? value : "";

function SettingsMenu({ onOpenSetting, onLogout, showUserManagement, showOrganizationPolicy,
  tenantScope, scopeError, switchingScope, onSwitchTenant, onReload }) {
  const [open, setOpen] = useState(false);
  const showTenantSelection = tenantScope?.tenants?.some((item) => item.kind === "organization")
    || (tenantScope?.tenants?.some(item => item.kind === "personal")
      && !tenantScope.tenants.some(item => item.tenant_id === tenantScope.current_tenant_id));
  const currentScope = tenantScope?.tenants?.find((item) => item.tenant_id === tenantScope.current_tenant_id);
  return <div className="notebook-settings-wrap">
    <button className="notebook-toolbar-button" type="button" aria-expanded={open} aria-haspopup="menu" onClick={() => setOpen((value) => !value)}><StudioIcon name="settings_sliders" size={16} /> 설정</button>
    {open && <div className="notebook-settings-menu" role="menu" aria-label="공통 설정">
      {showTenantSelection && <div className="notebook-scope-menu" aria-label="작업 범위">
        <span>현재 범위: {currentScope?.display_name ?? "확인 필요"}</span>
        {tenantScope.tenants.map((item) => <button key={item.tenant_id} role="menuitem"
          type="button" disabled={switchingScope || item.tenant_id === tenantScope.current_tenant_id}
          aria-current={item.tenant_id === tenantScope.current_tenant_id ? "true" : undefined}
          onClick={() => { setOpen(false); onSwitchTenant?.(item.tenant_id); }}>
          {item.kind === "personal" ? "개인" : "조직"} · {item.display_name}
        </button>)}
      </div>}
      <button role="menuitem" type="button" onClick={() => onReload?.()}>작업 범위 새로고침</button>
      {scopeError && <p className="notebook-scope-error" role="status">{scopeError === "TENANT_SWITCH_UNCERTAIN"
        ? "전환 결과를 확인할 수 없습니다. 본인 세션을 다시 확인한 뒤 전환할 수 있습니다."
        : "조직 범위를 확인할 수 없습니다. 다시 시도해 주세요."}</p>}
      {[['screen', '화면 설정'], ['license', '라이선스'], ['manual', '사용자 설명서'], ['model-connections', 'LLM 설정'], ['mcp-connections', 'MCP 연결'], ['organization-join', '조직 가입'], ...(showOrganizationPolicy ? [['organization-policy', '조직 정책']] : []), ...(showUserManagement ? [['user-management', '사용자 관리'], ['organization-admin', '조직 관리'], ['tts-engines', '음성 엔진'], ['knowledge-connectors', '지식 연결'], ['answer-comparison', '답변 비교']] : [])].map(([id, label]) =>
        <button key={id} role="menuitem" type="button" onClick={() => { setOpen(false); onOpenSetting?.(id); }}>{label}</button>)}
      <button role="menuitem" type="button" onClick={() => { setOpen(false); onLogout?.(); }}>로그아웃</button>
    </div>}
  </div>;
}

function CreateDialog({ onClose, onCreate }) {
  const dialogRef = useRef(null);
  const titleRef = useRef(null);
  const pendingRef = useRef(false);
  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const [saving, setSaving] = useState(false);
  const [safeError, setSafeError] = useState(null);
  useEffect(() => { focusInitialModalControl(dialogRef.current); }, []);
  const submit = async (event) => {
    event.preventDefault();
    if (!title.trim() || pendingRef.current) return;
    pendingRef.current = true;
    setSaving(true);
    setSafeError(null);
    try {
      await onCreate?.({ title, description: description || null });
      onClose();
    } catch (error) {
      setSafeError(safeCreateError(error?.message) ? error.message : "NOTEBOOK_CREATE_FAILED");
    } finally {
      pendingRef.current = false;
      setSaving(false);
    }
  };
  return <div className="notebook-dialog-backdrop" role="presentation">
    <form ref={dialogRef} className="notebook-dialog" role="dialog" aria-modal="true" aria-labelledby="new-notebook-title" onSubmit={submit} onKeyDown={(event) => {
      if (event.key === "Escape") { event.preventDefault(); onClose(); return; }
      trapModalTab(event.currentTarget, event);
    }}>
      <div className="notebook-dialog-heading"><h2 id="new-notebook-title">새 Notebook</h2><button type="button" aria-label="닫기" onClick={onClose}>×</button></div>
      <label>제목<input ref={titleRef} autoFocus data-modal-initial-focus maxLength={120} required value={title} onChange={(event) => setTitle(event.target.value)} /></label>
      <label>설명 <span>(선택)</span><textarea maxLength={500} value={description} onChange={(event) => setDescription(event.target.value)} /></label>
      {safeError && <p className="notebook-dialog-error" role="alert">{safeError}</p>}
      <div className="notebook-dialog-actions"><button type="button" onClick={onClose}>취소</button><button className="primary" disabled={!title.trim() || saving} type="submit">{saving ? "만드는 중…" : "만들기"}</button></div>
    </form>
  </div>;
}

function DeleteDialog({ notebook, onClose, onDelete }) {
  const [title, setTitle] = useState(""); const [error, setError] = useState(null); const [pending, setPending] = useState(false);
  const submit = async (event) => { event.preventDefault(); if (title !== notebook.title || pending) return; setPending(true); setError(null); try { await onDelete(notebook, title); onClose(); } catch (e) { setError(SAFE_DELETE_ERRORS.has(e?.message) ? e.message : "NOTEBOOK_DELETE_FAILED"); setPending(false); } };
  return <div className="notebook-dialog-backdrop"><DialogSection as="form" className="notebook-dialog" label="노트북 삭제" busy={pending} onClose={onClose} onSubmit={submit}><div className="notebook-dialog-heading"><h2>노트북 삭제<InfoTip label="노트북 삭제">올린 자료와 동기화한 자료도 서버에서 함께 지워집니다. 다른 노트북에서도 쓰는 자료와 PC의 원본 파일은 남습니다.</InfoTip></h2><button type="button" aria-label="닫기" onClick={onClose}>×</button></div><p>삭제할 노트북: <strong>{notebook.title}</strong></p><label>삭제를 확인하려면 제목을 입력하세요<input autoFocus value={title} onChange={(e) => setTitle(e.target.value)} /></label>{error && <p className="notebook-dialog-error" role="alert">{error}</p>}<div className="notebook-dialog-actions"><button type="button" onClick={onClose}>취소</button><button className="primary" disabled={title !== notebook.title || pending} type="submit">{pending ? "삭제 중…" : "영구 삭제"}</button></div></DialogSection></div>;
}

function NotebookCard({ notebook, viewMode, onOpenNotebook, onRequestDelete }) {
  const [menu, setMenu] = useState(false);
  const actionsRef = useRef(null);
  const menuButtonRef = useRef(null);
  useEffect(() => {
    if (!menu) return undefined;
    const closeOutside = ({ target }) => { if (!actionsRef.current?.contains(target)) setMenu(false); };
    const closeOnEscape = ({ key }) => { if (key === "Escape") { setMenu(false); menuButtonRef.current?.focus(); } };
    document.addEventListener("pointerdown", closeOutside);
    document.addEventListener("keydown", closeOnEscape);
    return () => {
      document.removeEventListener("pointerdown", closeOutside);
      document.removeEventListener("keydown", closeOnEscape);
    };
  }, [menu]);
  return <div className={`notebook-card notebook-card-${viewMode}${menu ? " menu-open" : ""}`}>
    <button className="notebook-card-main" type="button" onClick={() => onOpenNotebook?.({ notebookId: notebook.notebook_id, mode: "existing" })} aria-label={`${safeText(notebook.title)} Notebook 열기`}>
    <span className="notebook-card-art" aria-hidden="true"><span><StudioIcon name="sparkle" size={28} /></span></span>
    <span className="notebook-card-body"><strong>{safeText(notebook.title)}</strong><span>Source {notebook.source_count} · 산출물 {notebook.output_count}</span><span>{new Date(notebook.updated_at).toLocaleString("ko-KR", { dateStyle: "medium", timeStyle: "short" })} · {STATUS_LABEL[notebook.status] ?? "확인 필요"}</span></span>
    <span className="notebook-card-arrow" aria-hidden="true">›</span>
    </button>
    <div ref={actionsRef} className="notebook-card-actions" onBlur={({ relatedTarget }) => { if (relatedTarget && !actionsRef.current?.contains(relatedTarget)) setMenu(false); }}>
      <button ref={menuButtonRef} type="button" className="notebook-card-menu-button" aria-label={`${safeText(notebook.title)} 메뉴`} aria-haspopup="menu" aria-expanded={menu} onClick={() => setMenu((v) => !v)}><StudioIcon name="more_vertical" size={18} /></button>
      {menu && <div className="notebook-card-menu" role="menu"><button role="menuitem" type="button" onClick={() => { menuButtonRef.current?.focus?.(); setMenu(false); onRequestDelete?.(notebook); }}>노트북 삭제</button></div>}
    </div>
  </div>;
}

export function NotebookHome({ state = "ready", notebooks = [], errorCode = null, showUserManagement = false, showOrganizationPolicy = false, displayIdentity = null, tenantScope = null, scopeError = null, switchingScope = false, onSwitchTenant, onReload, onCreate, onDelete, onOpenNotebook, onOpenSetting, onLogout }) {
  const homeRef = useRef(null);
  const surfaceRef = useRef(null);
  const createOpenerRef = useRef(null);
  const [search, setSearch] = useState("");
  const [sortMode, setSortMode] = useState("updated");
  const [viewMode, setViewMode] = useState("grid");
  const [creating, setCreating] = useState(false);
  const [deletingNotebook, setDeletingNotebook] = useState(null);
  useEffect(() => {
    const home = homeRef.current;
    const badge = home?.ownerDocument.querySelector?.(".web-shell-runtime");
    if (!badge) return;
    // 고정 배너의 실제 점유 하단만 S41에 예약한다. 배너 상태/동작과 다른 화면은 바꾸지 않는다.
    const measure = () => {
      const box = badge.getBoundingClientRect();
      // 배너가 화면 위쪽에 있을 때만 그 아래를 예약한다(아래쪽에 두면 bottom 값이 화면 높이라 본문이 밀려 내려간다).
      const occupied = box.top < window.innerHeight / 2 ? Math.max(0, box.bottom) : 0;
      home.style.setProperty("--nh-shell-occupied", `${occupied}px`);
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(badge);
    window.addEventListener("resize", measure);
    return () => {
      observer.disconnect();
      window.removeEventListener("resize", measure);
      home.style.removeProperty("--nh-shell-occupied");
    };
  }, []);
  useEffect(() => {
    setBackgroundInert(surfaceRef.current, creating || Boolean(deletingNotebook));
    return () => setBackgroundInert(surfaceRef.current, false);
  }, [creating, deletingNotebook]);
  const visible = useMemo(() => notebooks
    .filter((item) => safeText(item.title).toLocaleLowerCase("ko-KR").includes(search.trim().toLocaleLowerCase("ko-KR")))
    .sort((a, b) => sortMode === "title"
      ? safeText(a.title).localeCompare(safeText(b.title), "ko-KR")
      : safeText(b.updated_at).localeCompare(safeText(a.updated_at))), [notebooks, search, sortMode]);
  const create = async (input) => {
    const notebook = await onCreate?.(input);
    if (notebook?.notebook_id) onOpenNotebook?.({ notebookId: notebook.notebook_id, mode: "empty" });
  };

  const closeCreate = () => {
    setCreating(false);
    queueMicrotask(() => createOpenerRef.current?.focus?.());
  };

  return <main ref={homeRef} className="notebook-home" aria-busy={state === "loading"}>
    <div ref={surfaceRef} className="notebook-home-surface">
    <header className="notebook-home-header"><a className="notebook-brand" href="#notebook-home" aria-label="Daon2-User 홈"><span aria-hidden="true">D</span>Daon2-User</a><div className="notebook-session-identity" aria-label="현재 접속자">{displayIdentity || "현재 사용자"}</div><SettingsMenu onOpenSetting={onOpenSetting} onLogout={onLogout} showUserManagement={showUserManagement} showOrganizationPolicy={showOrganizationPolicy} tenantScope={tenantScope} scopeError={scopeError} switchingScope={switchingScope} onSwitchTenant={onSwitchTenant} onReload={onReload} /></header>
    <section id="notebook-home" className="notebook-home-content" aria-labelledby="notebook-home-title">
      <div className="notebook-home-intro"><div><h1 id="notebook-home-title">지식에서 결과까지, 하나의 Notebook에서</h1></div><button ref={createOpenerRef} className="notebook-create-button" type="button" onClick={() => setCreating(true)}><StudioIcon name="add" size={16} /> 새 Notebook</button></div>
      <div className="notebook-home-tools">
        <label className="notebook-search" htmlFor="notebook-search"><span aria-hidden="true"><StudioIcon name="search" size={16} /></span><input id="notebook-search" type="search" placeholder="Notebook 제목 검색" value={search} onChange={(event) => setSearch(event.target.value)} /></label>
        <label className="sr-only" htmlFor="notebook-sort">정렬</label><select id="notebook-sort" value={sortMode} onChange={(event) => setSortMode(event.target.value)}><option value="updated">최근 수정</option><option value="title">제목</option></select>
        <div className="notebook-view-toggle" role="group" aria-label="보기 방식"><button className={viewMode === "grid" ? "selected" : ""} aria-pressed={viewMode === "grid"} aria-label="바둑판 보기" title="바둑판 보기" type="button" onClick={() => setViewMode("grid")}>▦</button><button className={viewMode === "list" ? "selected" : ""} aria-pressed={viewMode === "list"} aria-label="목록 보기" title="목록 보기" type="button" onClick={() => setViewMode("list")}>☷</button></div>
      </div>
      {state === "loading" && <div id="notebook-home-loading" className="notebook-state" role="status"><span className="notebook-spinner" />Notebook을 불러오는 중입니다.</div>}
      {state === "error" && <div id="notebook-home-error" className="notebook-state notebook-error" role="alert"><strong>Notebook을 불러오지 못했습니다.</strong><span>{safeText(errorCode) || "NOTEBOOK_UNAVAILABLE"}</span><button type="button" onClick={onReload}>다시 시도</button></div>}
      {state === "ready" && notebooks.length === 0 && <div id="notebook-home-empty" className="notebook-state"><span className="notebook-empty-symbol" aria-hidden="true"><StudioIcon name="add" size={28} /></span><strong>첫 Notebook을 만들어 보세요</strong><span>제목과 선택 설명만 입력하면 빈 작업 공간이 열립니다.</span><button type="button" onClick={(event) => { createOpenerRef.current = event.currentTarget; setCreating(true); }}>새 Notebook</button></div>}
      {state === "ready" && notebooks.length > 0 && <><p className="notebook-result-count" aria-live="polite">Notebook {visible.length}개</p><div className={`notebook-collection ${viewMode}`}>
        {visible.map((notebook) => <NotebookCard key={notebook.notebook_id} notebook={notebook} viewMode={viewMode} onOpenNotebook={onOpenNotebook} onRequestDelete={setDeletingNotebook} />)}
        {visible.length === 0 && <div className="notebook-state"><strong>검색 결과가 없습니다.</strong><span>다른 제목으로 검색해 보세요.</span></div>}
      </div></>}
    </section></div>
    {creating && <CreateDialog onClose={closeCreate} onCreate={create} />}
    {deletingNotebook && <DeleteDialog notebook={deletingNotebook} onClose={() => setDeletingNotebook(null)} onDelete={onDelete} />}
  </main>;
}
