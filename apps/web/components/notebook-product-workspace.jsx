"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createNotebookContextWorkspaceAdapter } from "@daon2-user/ui/notebook-context-adapter";
import { ActualWorkspace, createWebProductWorkspaceAdapter } from "./actual-workspace.jsx";
import { getCurrentNotebookSession, getNotebook, getNotebookContext } from "../lib/notebook-api.js";
import { logoutCurrentSession } from "../lib/auth-api.js";
import { getStudioGenerationJob, listWorkspaceSources, listProductStudioOutputs, listStudioVersions } from "@daon2-user/ui/product-workspace-api";
import { concealProtectedRoute, revealProtectedRoute } from "../lib/protected-route-guard.js";

const SAFE_ID = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/u;
const SAFE_ERRORS = new Set(["NOTEBOOK_NOT_FOUND", "NOTEBOOK_UNAVAILABLE", "NOTEBOOK_CONTEXT_INVALID"]);
const replaceLocation = (path) => window.location.replace(path);
const locationSearch = () => window.location.search || "";
const SESSION_FIELDS = ["session_id", "user_id", "tenant_id", "workspace_id"];
const sameSession = (first, current) => SESSION_FIELDS.every((key) =>
  typeof first?.[key] === "string" && SAFE_ID.test(first[key]) && !/\s/u.test(first[key]) && first[key] === current?.[key]);

function notificationSelection(search) {
  const params = new URLSearchParams(search);
  const entries = [...params];
  if (!entries.length) return {};
  const keys = {run_id:"runId",studio_job_id:"studioJobId",source_version_id:"sourceVersionId",output_version_id:"outputVersionId"};
  if (entries.length !== 1 || !Object.hasOwn(keys, entries[0][0])
    || !SAFE_ID.test(entries[0][1]) || /\s/u.test(entries[0][1])) throw new Error("NOTEBOOK_CONTEXT_INVALID");
  return { [keys[entries[0][0]]]:entries[0][1] };
}

export function NotebookProductWorkspace({
  notebookId,
  getSession = getCurrentNotebookSession,
  getSelectedNotebook = getNotebook,
  getSelectedContext = getNotebookContext,
  getSelectedJob = getStudioGenerationJob,
  getLocationSearch = locationSearch,
  getTargetSources = listWorkspaceSources,
  getTargetOutputs = listProductStudioOutputs,
  getTargetVersions = listStudioVersions,
  createWorkspaceAdapter = createWebProductWorkspaceAdapter,
  navigate = replaceLocation,
}) {
  const logoutPending = useRef(false);
  const requestEpoch = useRef(0);
  const protectedRoot = useRef(null);
  const loadedSession = useRef(null);
  const viewRef = useRef(null);
  const [sessionValidated, setSessionValidated] = useState(false);
  const [view, setView] = useState({ state: "loading", workspaceId: null, notebook: null, context: null, error: null });
  viewRef.current = view;

  const conceal = useCallback(() => {
    concealProtectedRoute(protectedRoot.current);
    setSessionValidated(false);
  }, []);
  const reveal = useCallback(() => {
    revealProtectedRoute(protectedRoot.current);
    setSessionValidated(true);
  }, []);

  const load = useCallback(async (signal) => {
    const epoch = ++requestEpoch.current;
    const active = () => !signal?.aborted && requestEpoch.current === epoch;
    conceal();
    if (!SAFE_ID.test(notebookId || "")) {
      setView({ state: "error", workspaceId: null, context: null, error: "NOTEBOOK_NOT_FOUND" });
      reveal();
      return;
    }
    setView((current) => ({ ...current, state: "loading", error: null }));
    try {
      const selection = notificationSelection(getLocationSearch());
      const session = await getSession({ signal });
      if (!active()) return;
      if (session.password_change_required) {
        navigate("/password-change");
        return;
      }
      if (!sameSession(session, session)) throw new Error("NOTEBOOK_UNAVAILABLE");
      loadedSession.current = session;
      const notebook = await getSelectedNotebook(session.workspace_id, notebookId, { signal });
      if (!active()) return;
      let selected, notice = null, initialStudioOutput = null;
      const contextSelection = selection.runId ? {runId:selection.runId}
        : selection.studioJobId ? {studioJobId:selection.studioJobId} : {};
      try {
        selected = await getSelectedContext(session.workspace_id, notebookId, { signal, ...contextSelection });
      } catch (error) {
        if (!active()) return;
        if (!selection.runId || error?.message !== "QUESTION_FAILED") throw error;
        // 실패를 검증한 뒤에만 기존 정상 대화를 별도로 불러온다. 대상 선택 성공으로 가장하지 않는다.
        notice = "선택한 질문 처리가 실패했습니다. 새 질문으로 다시 요청해 주세요.";
        selected = await getSelectedContext(session.workspace_id, notebookId, { signal });
      }
      if (!active()) return;
      if (!notice && selection.runId && selected.data?.conversation?.answer?.run_id !== selection.runId) throw new Error("NOTEBOOK_CONTEXT_INVALID");
      if (selection.studioJobId) {
        // 본인/Notebook/현재 자료 검증이 끝난 context 이후 기존 공유 GET 계약을 그대로 사용한다.
        const job = await getSelectedJob(session.workspace_id, selection.studioJobId, { notebookId, signal });
        if (!active()) return;
        const messages = { failed:"선택한 Studio 작업이 실패했습니다.", unavailable:"선택한 Studio 작업을 현재 처리할 수 없습니다.",
          queued:"선택한 Studio 작업이 대기 중입니다.", leased:"선택한 Studio 작업을 준비 중입니다.",
          generating:"선택한 Studio 작업을 생성 중입니다.", completed:"선택한 Studio 작업이 완료됐습니다." };
        if (job?.job_id !== selection.studioJobId || !Object.hasOwn(messages, job.status)) throw new Error("NOTEBOOK_CONTEXT_INVALID");
        notice = messages[job.status];
      }
      if (selection.sourceVersionId) {
        const bound = selected.data?.sources?.find(item=>item.source_version_id===selection.sourceVersionId);
        if (!bound) throw new Error("NOTEBOOK_NOT_FOUND");
        const sources = await getTargetSources(session.workspace_id, {notebookId,signal});
        if (!active()) return;
        const targets = Array.isArray(sources) ? sources.filter(item=>item.source_version_id===selection.sourceVersionId && item.source_id===bound.source_id) : [];
        if (targets.length!==1) throw new Error("NOTEBOOK_NOT_FOUND");
      }
      if (selection.outputVersionId) {
        if (!selected.data?.output_version_ids?.includes(selection.outputVersionId)) throw new Error("NOTEBOOK_NOT_FOUND");
        const result = await getTargetOutputs(session.workspace_id, {notebookId,signal});
        if (!active()) return;
        if (!Array.isArray(result?.outputs)) throw new Error("NOTEBOOK_CONTEXT_INVALID");
        for (const output of result.outputs) {
          if (!selected.data.studio_output_ids.includes(output.studio_output_id)) continue;
          const versions = await getTargetVersions(session.workspace_id,output.studio_output_id,{notebookId,signal});
          if (!active()) return;
          const matches = versions.filter(item=>item.output_version_id===selection.outputVersionId);
          if (matches.length>1) throw new Error("NOTEBOOK_CONTEXT_INVALID");
          if (matches.length===1) {
            initialStudioOutput = {...output,...matches[0],versions};
            break;
          }
        }
        if (!initialStudioOutput) throw new Error("NOTEBOOK_NOT_FOUND");
      }
      const currentSession = await getSession({ signal });
      if (!active()) return;
      if (!sameSession(session, currentSession) || currentSession.password_change_required) throw new Error("NOTEBOOK_UNAVAILABLE");
      if (active()) setView({
        state: "ready", workspaceId: session.workspace_id, notebook: notebook.data, context: selected.data,
        error: null, notice, initialSourceVersionId:selection.sourceVersionId ?? null, initialStudioOutput,
      });
      if (active()) reveal();
    } catch (error) {
      if (!active()) return;
      if (error?.message === "AUTHENTICATION_REQUIRED") {
        navigate("/");
        return;
      }
      setView({
        state: "error", workspaceId: null, notebook: null, context: null,
        error: SAFE_ERRORS.has(error?.message) ? error.message : "NOTEBOOK_UNAVAILABLE",
      });
      reveal();
    }
  }, [conceal, getSelectedContext, getSelectedNotebook, getSelectedJob, getLocationSearch, getTargetSources,
    getTargetOutputs, getTargetVersions, getSession, navigate, notebookId, reveal]);

  useEffect(() => {
    const controller = new AbortController();
    void load(controller.signal);
    return () => { requestEpoch.current += 1; controller.abort(); };
  }, [load]);

  useEffect(() => {
    let controller = null;
    const revalidate = () => {
      conceal();
      controller?.abort();
      controller = new AbortController();
      void load(controller.signal);
    };
    // 창이 다시 포커스를 받을 때(캡처 도구·다른 창을 다녀온 경우): 세션만 조용히 확인하고, 같은 세션이면 화면·입력·오류를 그대로 보여 준다.
    // 불러오던 중이었거나 세션이 달라졌을 때만 처음부터 다시 불러온다.
    const softRevalidate = async () => {
      if (viewRef.current?.state !== "ready" || !loadedSession.current) { revalidate(); return; }
      conceal(); // 세션을 확인하는 동안은 가려 둔다(화면 상태는 그대로 두고 숨김만 한다).
      controller?.abort();
      controller = new AbortController();
      const signal = controller.signal;
      try {
        const current = await getSession({ signal });
        if (signal.aborted) return;
        if (current.password_change_required) { navigate("/password-change"); return; }
        if (!sameSession(loadedSession.current, current)) { revalidate(); return; }
        reveal();
      } catch (error) {
        if (signal.aborted) return;
        if (error?.message === "AUTHENTICATION_REQUIRED") { navigate("/"); return; }
        revalidate();
      }
    };
    const onPageShow = (event) => { if (event.persisted) revalidate(); };
    const onPageHide = () => { requestEpoch.current += 1; controller?.abort(); conceal(); };
    // 포커스를 잃는 것만으로는 진행 중인 요청을 취소하지 않고 화면만 가린다.
    // 단, 포커스가 이 문서 안의 iframe(스튜디오 웹 페이지 칸)으로 옮겨 간 것이면 창을 떠난 것이 아니므로 가리지 않는다.
    // 이때 window blur는 activeElement가 바뀐 뒤에 판단해야 하므로 한 틱 미룬다.
    let focusInFrame = false;
    const onBlur = () => {
      setTimeout(() => {
        if (document.activeElement instanceof HTMLIFrameElement && document.hasFocus()) { focusInFrame = true; return; }
        conceal();
      }, 0);
    };
    // iframe에서 앱으로 포커스가 돌아온 것은 창 재진입이 아니므로 세션 재확인(가림)을 하지 않는다.
    const onFocus = () => { if (focusInFrame) { focusInFrame = false; return; } void softRevalidate(); };
    const onVisibility = () => { if (document.visibilityState === "hidden") conceal(); else void softRevalidate(); };
    window.addEventListener("pageshow", onPageShow);
    window.addEventListener("pagehide", onPageHide);
    window.addEventListener("popstate", revalidate);
    window.addEventListener("blur", onBlur);
    window.addEventListener("focus", onFocus);
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      controller?.abort();
      window.removeEventListener("pageshow", onPageShow);
      window.removeEventListener("pagehide", onPageHide);
      window.removeEventListener("popstate", revalidate);
      window.removeEventListener("blur", onBlur);
      window.removeEventListener("focus", onFocus);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [conceal, load]);

  const adapter = useMemo(() => view.state === "ready"
    ? createNotebookContextWorkspaceAdapter(
      createWorkspaceAdapter(view.workspaceId, view.context.notebook_id), view.context,
    )
    : null, [view, createWorkspaceAdapter]);

  const handleLogout = async () => {
    if (logoutPending.current) return;
    logoutPending.current = true;
    try {
      await logoutCurrentSession();
      setView({ state: "loading", workspaceId: null, context: null, error: null });
      window.location.replace("/");
    } finally {
      logoutPending.current = false;
    }
  };

  if (view.state === "loading") return <main className="notebook-route-state" aria-busy="true">Notebook을 불러오는 중입니다.</main>;
  if (view.state === "error") return <main className="notebook-route-state" role="alert">
    <p>{view.error}</p>
    <button type="button" onClick={() => window.location.assign("/notebooks")}>Notebook 홈으로</button>
  </main>;
  return <div ref={protectedRoot} hidden={!sessionValidated} inert={!sessionValidated}
    aria-hidden={!sessionValidated ? "true" : undefined} data-session-validated={sessionValidated ? "true" : "false"}>
    {view.notice && <p className="notebook-route-state" role="status">{view.notice}</p>}
    <ActualWorkspace workspaceId={view.workspaceId} notebookId={view.context.notebook_id} notebookTitle={view.notebook?.title}
      initialSourceVersionId={view.initialSourceVersionId} initialStudioOutput={view.initialStudioOutput}
      adapter={adapter} onLogout={() => void handleLogout()} />
  </div>;
}
