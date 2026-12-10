"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { InfoTip } from "./info-tip.jsx";
import { msg } from "./studio-messages.ko.js";

// 문서 템플릿 설정 화면(WO-N11 ③-0). api는 apps/web/app/settings/document-templates/page.jsx가 만든다.
// 조직 템플릿 목록(listOrg)이 403이면 관리자가 아니다: 조직 쓰기 버튼(올리기·기본으로·지우기·조직 기본으로 올리기)을 그리지 않는다.
// api: { listOrg, upload(file), setDefault(id), deleteOrg(id), listWorkspace?, download?(id), rename?(id, name), deleteWorkspace?(id), promote?(id) }
// 작업공간 함수는 작업공간이 있을 때만 준다. canEdit=false(작업공간 편집 권한 없음)면 이름 바꾸기·지우기를 그리지 않는다.
// 지금 웹 설정 화면에는 작업공간 편집 권한 신호가 없어 기본값(true)을 쓰고, 권한이 없으면 서버 403 안내를 보인다.

const errorText = (error) => {
  switch (error?.code) {
    case "UNSUPPORTED_FORMAT": case "MIME_MISMATCH": return msg("dtpl.error.format");
    case "REQUEST_TOO_LARGE": case "LIMIT_EXCEEDED": return msg("dtpl.error.too_large");
    case "MACRO_NOT_ALLOWED": return msg("dtpl.error.macro");
    case "EXTERNAL_LINK_NOT_ALLOWED": return msg("dtpl.error.external");
    case "CORRUPTED_SOURCE": case "SOURCE_ENCRYPTED": return msg("dtpl.error.corrupted");
    case "DOCUMENT_TEMPLATE_INVALID": return msg("dtpl.error.name");
    case "TEMPLATE_UNKNOWN": return msg("dtpl.error.unknown");
    case "TEMPLATE_UNAVAILABLE": return msg("dtpl.error.unavailable");
    default: return error?.status === 403 ? msg("dtpl.error.forbidden") : msg("dtpl.error.generic");
  }
};

function defaultSave({ bytes, filename, contentType }) {
  const url = globalThis.URL.createObjectURL(new Blob([bytes], { type: contentType }));
  const anchor = globalThis.document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  globalThis.document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  setTimeout(() => globalThis.URL.revokeObjectURL(url), 60_000);
}

function TemplateRow({ template, admin, busy, actions }) {
  const [mode, setMode] = useState(null); // "rename" | "delete" | null
  const [name, setName] = useState(template.name);
  const label = (action) => msg("dtpl.row.label", { name: template.name, action: msg(action) });
  const isOrg = template.scope === "org";
  return <tr>
    <td>{template.name} {template.is_org_default ? <span className="studio-badge">{msg("dtpl.default")}</span> : null}</td>
    <td>{template.format.toUpperCase()}</td>
    <td>{msg(`dtpl.origin.${template.origin}`)}</td>
    <td>
      {mode === "rename" ? <span>
        <input type="text" aria-label={msg("dtpl.name")} maxLength={80} value={name} onChange={(event) => setName(event.target.value)} />
        <button type="button" disabled={busy} onClick={() => { void actions.rename(template, name); setMode(null); }}>{msg("dtpl.save")}</button>
        <button type="button" onClick={() => { setMode(null); setName(template.name); }}>{msg("dtpl.cancel")}</button>
      </span> : mode === "delete" ? <span role="alert">
        {msg("dtpl.delete.confirm", { name: template.name })}
        <button type="button" disabled={busy} aria-label={label("dtpl.delete")} onClick={() => { void actions.remove(template); setMode(null); }}>{msg("dtpl.delete")}</button>
        <button type="button" onClick={() => setMode(null)}>{msg("dtpl.cancel")}</button>
      </span> : <>
        {actions.download ? <button type="button" disabled={busy} aria-label={label("dtpl.download")} onClick={() => void actions.download(template)}>{msg("dtpl.download")}</button> : null}
        {isOrg && admin && !template.is_org_default ? <button type="button" disabled={busy} aria-label={label("dtpl.set_default")} onClick={() => void actions.setDefault(template)}>{msg("dtpl.set_default")}</button> : null}
        {!isOrg && actions.rename ? <button type="button" disabled={busy} aria-label={label("dtpl.rename")} onClick={() => setMode("rename")}>{msg("dtpl.rename")}</button> : null}
        {(isOrg ? admin : Boolean(actions.removeWorkspace)) ? <button type="button" disabled={busy} aria-label={label("dtpl.delete")} onClick={() => setMode("delete")}>{msg("dtpl.delete")}</button> : null}
        {!isOrg && admin && actions.promote ? <button type="button" disabled={busy} aria-label={label("dtpl.promote")} onClick={() => void actions.promote(template)}>{msg("dtpl.promote")}</button> : null}
      </>}
    </td>
  </tr>;
}

function TemplateTable({ items, admin, busy, actions }) {
  return <div style={{ overflowX: "auto" }}><table className="connectors-table">
    <thead><tr><th scope="col">{msg("dtpl.col.name")}</th><th scope="col">{msg("dtpl.col.format")}</th><th scope="col">{msg("dtpl.col.origin")}</th><th scope="col">{msg("dtpl.col.actions")}</th></tr></thead>
    <tbody>{items.map((template) => <TemplateRow key={`${template.template_id}:${template.name}`} template={template} admin={admin} busy={busy} actions={actions} />)}</tbody>
  </table></div>;
}

export function DocumentTemplatesPane({ api, save = defaultSave, canEdit = true }) {
  const [state, setState] = useState({ status: "loading", admin: false, org: [], workspace: [] });
  const [notice, setNotice] = useState(null);
  const [busy, setBusy] = useState(false);
  const alive = useRef(true);
  const hasWorkspace = typeof api.listWorkspace === "function";

  const reload = useCallback(async () => {
    let admin = false;
    let org = [];
    let workspace = [];
    let failure = null;
    try {
      org = await api.listOrg();
      admin = true;
    } catch (error) {
      if (error?.status !== 403) failure = error;
    }
    if (hasWorkspace) {
      try {
        const all = await api.listWorkspace();
        workspace = all.filter((item) => item.scope === "workspace");
        if (!admin) org = all.filter((item) => item.scope === "org");
      } catch (error) {
        failure = failure ?? error;
      }
    }
    if (!alive.current) return;
    setState({ status: "ready", admin, org, workspace });
    if (failure) setNotice(errorText(failure));
  }, [api, hasWorkspace]);

  useEffect(() => {
    alive.current = true;
    void reload();
    return () => { alive.current = false; };
  }, [reload]);

  const run = async (work, done) => {
    setBusy(true);
    try {
      const result = await work();
      if (alive.current && done) setNotice(done(result));
    } catch (error) {
      if (alive.current) setNotice(errorText(error));
    } finally {
      await reload();
      if (alive.current) setBusy(false);
    }
  };

  const upload = async (event) => {
    const file = event.target.files?.[0];
    if (event.target) event.target.value = "";
    if (!file) return;
    await run(async () => api.upload({ name: file.name, bytes: typeof file.arrayBuffer === "function" ? new Uint8Array(await file.arrayBuffer()) : file.bytes }),
      (created) => msg("dtpl.done.upload", { name: created?.name ?? file.name }));
  };

  const actions = {
    download: hasWorkspace && typeof api.download === "function" ? (template) => run(async () => save(await api.download(template.template_id))) : null,
    setDefault: (template) => run(() => api.setDefault(template.template_id), () => msg("dtpl.done.default", { name: template.name })),
    rename: canEdit && typeof api.rename === "function" ? (template, name) => {
      const clean = String(name ?? "").trim();
      if (clean.length < 1 || clean.length > 80) { setNotice(msg("dtpl.error.name")); return Promise.resolve(); }
      return run(() => api.rename(template.template_id, clean), () => msg("dtpl.done.rename", { name: clean }));
    } : null,
    removeWorkspace: canEdit && typeof api.deleteWorkspace === "function",
    remove: (template) => run(() => (template.scope === "org" ? api.deleteOrg(template.template_id) : api.deleteWorkspace(template.template_id)),
      () => msg("dtpl.done.delete", { name: template.name })),
    promote: typeof api.promote === "function" ? (template) => run(() => api.promote(template.template_id), () => msg("dtpl.done.promote", { name: template.name })) : null,
  };

  return <section className="connectors-pane" aria-labelledby="dtpl-title">
    <header className="connectors-header"><h2 id="dtpl-title">{msg("dtpl.title")}<InfoTip label={msg("dtpl.title")}>{msg("dtpl.help")}</InfoTip></h2></header>
    {notice ? <p role="status" className="context-selection-status">{notice}</p> : null}
    {state.status === "loading" ? <p role="status">{msg("dtpl.loading")}</p> : <>
      <section aria-labelledby="dtpl-org-title" data-section="org">
        <header className="connectors-header">
          <h3 id="dtpl-org-title">{msg("dtpl.org")}{state.admin ? <InfoTip label={msg("dtpl.upload")}>{msg("dtpl.upload.help")}</InfoTip> : null}</h3>
          {state.admin ? <label className="studio-btn">{msg("dtpl.upload")}
            <input type="file" aria-label={msg("dtpl.upload")} accept=".pptx,.potx,.docx,.dotx" disabled={busy} onChange={(event) => void upload(event)} style={{ display: "none" }} /></label> : null}
        </header>
        {state.admin ? null : <p><small>{msg("dtpl.admin_only")}</small></p>}
        {state.org.length ? <TemplateTable items={state.org} admin={state.admin} busy={busy} actions={actions} /> : <p>{msg("dtpl.org.empty")}</p>}
      </section>
      <section aria-labelledby="dtpl-workspace-title" data-section="workspace">
        <h3 id="dtpl-workspace-title">{msg("dtpl.workspace")}</h3>
        {!hasWorkspace ? <p>{msg("dtpl.workspace.none")}</p>
          : state.workspace.length ? <TemplateTable items={state.workspace} admin={state.admin} busy={busy} actions={actions} />
            : <p>{msg("dtpl.workspace.empty")}</p>}
      </section>
    </>}
  </section>;
}

export default DocumentTemplatesPane;
