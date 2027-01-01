import { useCallback, useEffect, useRef, useState } from "react";
import { InfoTip } from "./info-tip.jsx";
import { DialogSection } from "./dialog-section.jsx";

// 설정 「MCP 연결」(WO-N14). 주소와 인증키를 넣고 연결하거나 끊는다. 노트북에서는 「MCP 선택」으로 쓸 것만 고른다.
// api는 apps/web/lib/mcp-connections-api.js와 같은 모양이다. 인증키는 보낸 뒤 화면에 남기지 않는다.

const LAW = "open_law";
const ERROR_TEXT = {
  MCP_CONNECTION_NAME_USED: "같은 이름의 연결이 있습니다.",
  MCP_CONNECTION_LIMIT: "더 연결할 수 없습니다. 쓰지 않는 연결을 끊어 주세요.",
  MCP_CONNECTION_NOT_FOUND: "이미 끊긴 연결입니다.",
  MCP_NAME_INVALID: "이름을 확인해 주세요.",
  MCP_ADDRESS_INVALID: "주소를 확인해 주세요.",
  MCP_HTTPS_REQUIRED: "https 주소만 연결할 수 있습니다.",
  MCP_ADDRESS_DENIED: "연결할 수 없는 주소입니다.",
  MCP_ADDRESS_ADMIN_ONLY: "내부망 주소는 관리자만 연결할 수 있습니다.",
  MCP_ADDRESS_NOT_MCP: "이 주소에 MCP 서버가 없습니다.",
  MCP_KEY_INVALID: "인증키를 확인해 주세요.",
  MCP_KEY_REQUIRED: "인증키를 넣어 주세요.",
  MCP_KEY_REJECTED: "서버가 인증키를 받지 않았습니다.",
  MCP_LAW_KEY_REJECTED: "인증키가 맞지 않거나, 신청할 때 이 서버의 IP를 등록하지 않았습니다.",
  MCP_HEADER_INVALID: "헤더 이름을 확인해 주세요.",
  MCP_SHARE_ADMIN_ONLY: "관리자만 함께 쓰도록 열 수 있습니다.",
  MCP_STORED_KEY_UNREADABLE: "저장한 인증키를 읽지 못했습니다. 인증키를 다시 넣어 주세요.",
  MCP_UNREACHABLE: "서버에 연결하지 못했습니다.",
  MCP_NO_TOOLS: "이 서버에는 쓸 수 있는 도구가 없습니다.",
  MCP_VERSION_UNSUPPORTED: "지원하지 않는 MCP 버전입니다.",
  MCP_BUSY: "서버가 바쁩니다. 잠시 후 다시 시도해 주세요.",
};
export const mcpErrorText = (code) => ERROR_TEXT[code] ?? "요청을 처리하지 못했습니다. 잠시 후 다시 시도해 주세요.";

const EMPTY = { preset: "", name: "", endpoint_url: "", auth_kind: "none", header_name: "", credential: "", shared: false };

function ConnectDialog({ canShare, onSubmit, onCancel, pending, error }) {
  const [form, setForm] = useState(EMPTY);
  const set = (patch) => setForm((current) => ({ ...current, ...patch }));
  const law = form.preset === LAW;
  const needsKey = law || form.auth_kind !== "none";
  const valid = (law || (form.name.trim() && form.endpoint_url.trim())) && (!needsKey || form.credential.trim())
    && (law || form.auth_kind !== "header" || form.header_name.trim());
  const submit = () => onSubmit({
    ...(law ? { preset: LAW } : { name: form.name.trim(), endpoint_url: form.endpoint_url.trim(), auth_kind: form.auth_kind,
      ...(form.auth_kind === "header" ? { header_name: form.header_name.trim() } : {}) }),
    ...(needsKey ? { credential: form.credential.trim() } : {}), shared: canShare && form.shared,
  });
  return <DialogSection className="connector-dialog" label="새 MCP 연결" busy={pending} onClose={onCancel}>
    <h3>새 MCP 연결</h3>
    <label>종류<select aria-label="종류" value={form.preset} disabled={pending} onChange={(event) => set({ preset: event.target.value })}>
      <option value="">주소로 연결</option><option value={LAW}>국가법령정보센터</option></select></label>
    {law ? null : <>
      <label>이름<input type="text" aria-label="이름" maxLength={80} value={form.name} disabled={pending} onChange={(event) => set({ name: event.target.value })} /></label>
      <label><span>주소<InfoTip label="주소">MCP 서버 안내에 나온 주소(Streamable HTTP)를 넣으세요. PC에서 프로그램을 실행하는 방식은 지원하지 않습니다.</InfoTip></span>
        <input type="url" aria-label="주소" autoComplete="off" value={form.endpoint_url} disabled={pending} onChange={(event) => set({ endpoint_url: event.target.value })} /></label>
      <label>인증<select aria-label="인증" value={form.auth_kind} disabled={pending} onChange={(event) => set({ auth_kind: event.target.value })}>
        <option value="none">없음</option><option value="bearer">인증키</option><option value="header">인증키(헤더 이름 지정)</option></select></label>
      {form.auth_kind === "header" ? <label>헤더 이름<input type="text" aria-label="헤더 이름" maxLength={64} value={form.header_name} disabled={pending} onChange={(event) => set({ header_name: event.target.value })} /></label> : null}
    </>}
    {needsKey ? <label><span>인증키{law ? <InfoTip label="국가법령정보센터 인증키">국가법령정보 공동활용 사이트에서 OPEN API를 신청하고 받은 키입니다. 신청할 때 이 서버의 IP도 등록해야 합니다.</InfoTip> : null}</span>
      <input type="password" aria-label="인증키" autoComplete="new-password" maxLength={8192} value={form.credential} disabled={pending} onChange={(event) => set({ credential: event.target.value })} /></label> : null}
    {canShare ? <label className="connector-tool"><input type="checkbox" aria-label="모두 함께 쓰기" checked={form.shared} disabled={pending} onChange={(event) => set({ shared: event.target.checked })} />모두 함께 쓰기
      <InfoTip label="모두 함께 쓰기">이 서버의 모든 사용자가 이 연결과 인증키로 조회합니다. 인증키 값은 보이지 않습니다.</InfoTip></label> : null}
    {error ? <p role="alert" className="inline-alert">{error}</p> : null}
    <div className="connector-dialog-actions">
      <button type="button" onClick={onCancel} disabled={pending}>취소</button>
      <button type="button" disabled={!valid || pending} onClick={submit}>{pending ? "연결 중…" : "연결"}</button>
    </div>
  </DialogSection>;
}

function KeyDialog({ connection, onSubmit, onCancel, pending, error }) {
  const [credential, setCredential] = useState("");
  return <DialogSection className="connector-dialog" label="인증키 바꾸기" busy={pending} onClose={onCancel}>
    <h3>{connection.name} 인증키</h3>
    <label>새 인증키<input type="password" aria-label="새 인증키" autoComplete="new-password" maxLength={8192} value={credential} disabled={pending} onChange={(event) => setCredential(event.target.value)} /></label>
    {error ? <p role="alert" className="inline-alert">{error}</p> : null}
    <div className="connector-dialog-actions">
      <button type="button" onClick={onCancel} disabled={pending}>취소</button>
      <button type="button" disabled={!credential.trim() || pending} onClick={() => onSubmit(credential.trim())}>저장</button>
    </div>
  </DialogSection>;
}

function ToolsDialog({ connection, onSubmit, onCancel, pending, error }) {
  const [chosen, setChosen] = useState(() => new Set(connection.tools.filter((tool) => tool.enabled).map((tool) => tool.name)));
  const toggle = (name) => setChosen((current) => { const next = new Set(current); if (next.has(name)) next.delete(name); else next.add(name); return next; });
  return <DialogSection className="connector-dialog" label="쓸 도구" busy={pending} onClose={onCancel}>
    <h3>{connection.name} 도구<InfoTip label="쓸 도구">조회하는 도구는 처음부터 켜져 있습니다. 내용을 바꾸거나 보낼 수 있는 도구는 꺼 두었습니다.</InfoTip></h3>
    <fieldset className="mcp-tool-list">
      {connection.tools.map((tool) => <div key={tool.name} className="mcp-tool-row">
        <label className="connector-tool"><input type="checkbox" aria-label={tool.name} checked={chosen.has(tool.name)} disabled={pending || !connection.mine} onChange={() => toggle(tool.name)} />{tool.name}</label>
        {tool.read ? null : <span className="connector-badge">변경 가능</span>}{tool.description ? <InfoTip label={`${tool.name} 설명`}>{tool.description}</InfoTip> : null}
      </div>)}
    </fieldset>
    {error ? <p role="alert" className="inline-alert">{error}</p> : null}
    <div className="connector-dialog-actions">
      <button type="button" onClick={onCancel} disabled={pending}>{connection.mine ? "취소" : "닫기"}</button>
      {connection.mine ? <button type="button" disabled={pending} onClick={() => onSubmit([...chosen])}>저장</button> : null}
    </div>
  </DialogSection>;
}

export function McpConnectionsPane({ api }) {
  const [state, setState] = useState({ status: "loading", connections: [], canShare: false, error: null });
  const [dialog, setDialog] = useState(null); // { type: "connect" | "key" | "tools" | "disconnect", connection?, pending, error }
  const [busy, setBusy] = useState(null);
  const [notice, setNotice] = useState(null);
  const alive = useRef(true);

  const reload = useCallback(async () => {
    try {
      const data = await api.list();
      if (alive.current) setState({ status: "ready", connections: data.connections, canShare: data.can_share, error: null });
    } catch (error) {
      if (alive.current) setState((current) => ({ ...current, status: "error", error: mcpErrorText(error?.code) }));
    }
  }, [api]);

  useEffect(() => {
    alive.current = true;
    void reload();
    return () => { alive.current = false; };
  }, [reload]);

  const open = (type, connection = null) => setDialog({ type, connection, pending: false, error: null });
  const close = () => setDialog(null);
  const run = async (action, done) => {
    const opened = dialog?.type;
    setDialog((current) => ({ ...current, pending: true, error: null }));
    setNotice(null);
    try {
      const result = await action();
      if (!alive.current) return;
      setNotice(done(result));
      // 조회 도구인지 알 수 없어 모두 꺼진 채 연결되면 바로 고르게 한다.
      setDialog(opened === "connect" && result?.tools?.length && !result.tools.some((tool) => tool.enabled)
        ? { type: "tools", connection: result, pending: false, error: null } : null);
      await reload();
    } catch (error) {
      if (alive.current) setDialog((current) => (current ? { ...current, pending: false, error: mcpErrorText(error?.code) } : current));
    }
  };
  const check = async (connection) => {
    setBusy(connection.connection_id);
    setNotice(null);
    try {
      const result = await api.check(connection.connection_id);
      if (alive.current) setNotice(`${connection.name}: ${result.status === "connected" ? "연결됨" : mcpErrorText(result.error_code)}`);
    } catch (error) {
      if (alive.current) setNotice(`${connection.name}: ${mcpErrorText(error?.code)}`);
    } finally {
      if (alive.current) { setBusy(null); await reload(); }
    }
  };

  const target = dialog?.connection;
  const dialogProps = dialog ? { pending: dialog.pending, error: dialog.error, onCancel: close } : null;
  return <section className="connectors-pane" aria-labelledby="mcp-connections-title">
    <header className="connectors-header">
      <h2 id="mcp-connections-title">MCP 연결<InfoTip label="MCP 연결">연결한 뒤 노트북의 Source 추가 → 「MCP 선택」에서 쓸 것을 고르세요. 질문에 맞는 검색어가 그 MCP 서버로 전달됩니다.</InfoTip></h2>
      <button type="button" onClick={() => open("connect")} disabled={state.status === "loading"}>새 MCP 연결</button>
    </header>
    {notice ? <p role="status" className="context-selection-status">{notice}</p> : null}
    {state.status === "loading" ? <p role="status">불러오는 중…</p> : null}
    {state.status === "error" ? <p role="alert">{state.error}</p> : null}
    {state.status === "ready" && !state.connections.length ? <p>연결한 MCP 없음</p> : null}
    {state.connections.length ? <table className="connectors-table">
      <thead><tr><th scope="col">이름</th><th scope="col">상태</th><th scope="col">도구</th><th scope="col">작업</th></tr></thead>
      <tbody>{state.connections.map((item) => <tr key={item.connection_id}>
        <td>{item.name}{item.shared ? <span className="connector-badge">함께 쓰기</span> : null}</td>
        <td><span className={`connector-status status-${item.status === "connected" ? "verified" : "failed"}`}>{item.status === "connected" ? "연결됨" : "연결 안 됨"}</span>
          {item.error_code ? <InfoTip label={`${item.name} 상태`}>{mcpErrorText(item.error_code)}</InfoTip> : null}</td>
        <td><button type="button" aria-label={`${item.name} 도구`} onClick={() => open("tools", item)}>{item.tools.filter((tool) => tool.enabled).length}/{item.tools.length}</button></td>
        <td>{item.mine ? <>
          <button type="button" aria-label={`${item.name} 확인`} disabled={busy === item.connection_id} onClick={() => void check(item)}>{busy === item.connection_id ? "확인 중…" : "확인"}</button>
          {item.auth_kind !== "none" ? <button type="button" aria-label={`${item.name} 인증키 바꾸기`} onClick={() => open("key", item)}>인증키</button> : null}
          <button type="button" aria-label={`${item.name} 끊기`} onClick={() => open("disconnect", item)}>끊기</button>
        </> : "관리자 연결"}</td>
      </tr>)}</tbody>
    </table> : null}
    {dialog?.type === "connect" ? <ConnectDialog {...dialogProps} canShare={state.canShare} onSubmit={(input) => void run(() => api.connect(input), (result) => `${result.name}: 연결됨`)} /> : null}
    {dialog?.type === "key" ? <KeyDialog {...dialogProps} connection={target} onSubmit={(key) => void run(() => api.replaceKey(target.connection_id, key), () => `${target.name}: 인증키 저장됨`)} /> : null}
    {dialog?.type === "tools" ? <ToolsDialog {...dialogProps} connection={target} onSubmit={(names) => void run(() => api.setTools(target.connection_id, names), () => `${target.name}: 도구 저장됨`)} /> : null}
    {dialog?.type === "disconnect" ? <DialogSection className="connector-dialog" label="MCP 연결 끊기" busy={dialog.pending} onClose={close}>
      <p>“{target.name}” 연결을 끊을까요?<InfoTip label="연결 끊기">저장한 인증키도 지웁니다. 이미 받은 답변의 근거와 가져온 소스는 남습니다.</InfoTip></p>
      {dialog.error ? <p role="alert" className="inline-alert">{dialog.error}</p> : null}
      <div className="connector-dialog-actions">
        <button type="button" disabled={dialog.pending} onClick={close}>취소</button>
        <button type="button" disabled={dialog.pending} onClick={() => void run(() => api.disconnect(target.connection_id), () => `${target.name}: 끊음`)}>연결 끊기</button>
      </div>
    </DialogSection> : null}
  </section>;
}

export default McpConnectionsPane;
