"use client";

import { DocumentTemplatesPane } from "@daon2-user/ui/document-templates";
import { useSearchParams } from "next/navigation";
import { Suspense, useMemo } from "react";

import {
  deleteOrgDocumentTemplate, deleteWorkspaceDocumentTemplate, downloadDocumentTemplate, listOrgDocumentTemplates, listWorkspaceDocumentTemplates,
  promoteDocumentTemplate, renameDocumentTemplate, setOrgDefaultDocumentTemplate, uploadOrgDocumentTemplate,
} from "../../../lib/document-templates-api.js";

const WORKSPACE_ID = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/u;

function DocumentTemplatesContent() {
  const searchParams = useSearchParams();
  const raw = searchParams.get("workspace_id") || "";
  const workspaceId = WORKSPACE_ID.test(raw) ? raw : "";
  const api = useMemo(() => ({
    listOrg: listOrgDocumentTemplates,
    upload: uploadOrgDocumentTemplate,
    setDefault: setOrgDefaultDocumentTemplate,
    deleteOrg: deleteOrgDocumentTemplate,
    ...(workspaceId ? {
      listWorkspace: () => listWorkspaceDocumentTemplates(workspaceId),
      download: (id) => downloadDocumentTemplate(workspaceId, id),
      rename: (id, name) => renameDocumentTemplate(workspaceId, id, name),
      deleteWorkspace: (id) => deleteWorkspaceDocumentTemplate(workspaceId, id),
      promote: (id) => promoteDocumentTemplate(workspaceId, id),
    } : {}),
  }), [workspaceId]);
  return <main className="knowledge-connectors-page">
    <nav className="organization-settings-navigation"><a href="/notebooks">Notebook으로</a> · <a href="/settings/authoring-templates">작성 템플릿</a></nav>
    <DocumentTemplatesPane api={api} />
  </main>;
}

export default function DocumentTemplatesPage() {
  return <Suspense fallback={<p role="status">문서 템플릿을 불러오는 중입니다.</p>}>
    <DocumentTemplatesContent />
  </Suspense>;
}
