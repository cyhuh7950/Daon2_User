"use client";

import { createProductWorkspaceState } from "@daon2-user/ui/product-workspace-model";
import { ProductWorkspaceShell } from "@daon2-user/ui/product-workspace-shell";
import { ProviderSettingsWorkspace } from "@daon2-user/ui/provider-settings-workspace";
import { getDocumentProcessingStatus, reprocessSource, uploadSource } from "../lib/source-upload-api.js";
import { createStudioV2Adapter } from "@daon2-user/ui/studio-v2-adapter";
import { askGroundedQuestion, authorizeGroundedQuestion, citationContentUrl } from "@daon2-user/ui/question-answering-api";
import { createGroundedReport, createStudioGeneration, getStudioGenerationJob, createStudioVersion, createStudioAction, downloadStudioExport, getWorkspaceOperationsStatus, getWorkspaceOutputVersionSettings, issueStudioStepUp, listProductStudioOutputs, listStudioOutputs, listStudioVersions, listWorkspaceConnectors, listWorkspaceKnowledgePackages, listWorkspaceSources, reconnectWorkspaceConnector, registerWorkspaceConnector, unregisterWorkspaceConnector, saveWorkspaceOutputVersionSettings, unbindWorkspaceSource } from "@daon2-user/ui/product-workspace-api";
import { issueStudioExportStepUp } from "@daon2-user/ui/product-workspace-api";
import { getStudioApprovalPolicy, saveStudioApprovalPolicy, issueStudioApprovalPolicyStepUp, withdrawStudioApprovalRequest, listStudioApprovalNotices, markStudioApprovalNoticeRead } from "@daon2-user/ui/product-workspace-api";
import { approveWorkspaceSyncOperation, listWorkspaceSyncOperations } from "@daon2-user/ui/sync-approval-settings-api";
import { getEffectiveEgressPolicy } from "@daon2-user/ui/egress-policy-api";
import { applyCurrentOrganizationLicenseWithStepUp, getWorkspaceLicense } from "../lib/license-api.js";
import { downloadManualAsset, getManualManifest, readManualDocument } from "@daon2-user/ui/manual-api";
import { cancelSourceDeletionRequest, getSourceDeletionRequest, issueSourceDeletionStepUp, requestSourceDeletion } from "../lib/source-retention-api.js";
import { importWebsiteSource, getWebsiteSnapshot, validWebsiteUrl } from '@daon2-user/ui/website-source-api';
import { searchOpenLaw,previewOpenLaw,importOpenLaw,getOpenLawSnapshot,getOpenLawCitation,listWorkspaceConnectorSources } from '@daon2-user/ui/product-workspace-api';
import { getNotebookKnowledgeScopes, getNotebookKnowledgeStatus, listDaonKnowledgeScopes, saveNotebookKnowledgeScopes } from "@daon2-user/ui/daon-knowledge-scopes-api";

export function createWebProductWorkspaceAdapter(workspaceId, notebookId) {
  const notebookOptions = (options = {}) => (notebookId
    ? { ...options, notebookId }
    : options);
  const notebookInput = (input = {}) => (notebookId
    ? { ...input, notebookId }
    : input);
  return Object.freeze({
    studioV2: createStudioV2Adapter(workspaceId, notebookId),
    listSources: (options) => listWorkspaceSources(workspaceId, notebookOptions(options)),
    listSourceFailureReasons: (options) => listWorkspaceSources(workspaceId, { ...notebookOptions(options), includeFailureReason: true }),
    searchOpenLaw: (input,options={}) => searchOpenLaw(workspaceId,{...input,notebook_id:notebookId ?? options.notebookId},options),
    previewOpenLaw: (input,options={}) => previewOpenLaw(workspaceId,{...input,notebook_id:notebookId ?? options.notebookId},options),
    importOpenLaw: (input,options={}) => importOpenLaw(workspaceId,{...input,notebook_id:notebookId ?? options.notebookId},options),
    getOpenLawSnapshot: (version,options) => getOpenLawSnapshot(workspaceId,version,notebookOptions(options)),
    getOpenLawCitation: (citation,options) => getOpenLawCitation(workspaceId,citation,notebookOptions(options)),
    listConnectorSources: (connectorId,options) => listWorkspaceConnectorSources(workspaceId,connectorId,options),
    validWebsiteUrl,
    importWebsite: ({url,publicPageConfirmed}, options = {}) => importWebsiteSource(workspaceId,
      {notebook_id:notebookId ?? options.notebookId,url,public_page_confirmed:publicPageConfirmed},options),
    getWebsiteSnapshot: (sourceVersionId, options) => getWebsiteSnapshot(workspaceId,sourceVersionId,notebookOptions(options)),
    unbindSource: (source, options = {}) => unbindWorkspaceSource(workspaceId, { sourceId: source?.sourceId, sourceVersionId: source?.sourceVersionId }, { ...notebookOptions(options), etag: options.etag ?? options.bindingEtag }),
    requestSourceDeletion: (source, options) => requestSourceDeletion(source.sourceId, notebookOptions(options)),
    issueSourceDeletionStepUp,
    getSourceDeletionRequest,
    cancelSourceDeletionRequest,
    listKnowledgePackages: (options) => listWorkspaceKnowledgePackages(workspaceId, options),
    listDaonKnowledgeScopes: (options) => listDaonKnowledgeScopes(workspaceId, options),
    getNotebookKnowledgeScopes: (options = {}) => getNotebookKnowledgeScopes(workspaceId, notebookId ?? options.notebookId, options),
    getNotebookKnowledgeStatus: (options = {}) => getNotebookKnowledgeStatus(workspaceId, notebookId ?? options.notebookId, options),
    saveNotebookKnowledgeScopes: (items, options = {}) => saveNotebookKnowledgeScopes(workspaceId, notebookId ?? options.notebookId, items, options),
    listConnectors: (options) => listWorkspaceConnectors(workspaceId, options),
    registerConnector: (input, options) => registerWorkspaceConnector(workspaceId, input, options),
    reconnectConnector: (connectorId, options) => reconnectWorkspaceConnector(workspaceId, connectorId, options),
    unregisterConnector: (connectorId, options) => unregisterWorkspaceConnector(workspaceId, connectorId, options),
    getOperationsStatus: (options) => getWorkspaceOperationsStatus(workspaceId, options),
    getOutputVersionSettings: (options) => getWorkspaceOutputVersionSettings(workspaceId, options),
    saveOutputVersionSettings: (settings, options) => saveWorkspaceOutputVersionSettings(workspaceId, settings, options),
    listSyncOperations: (options) => listWorkspaceSyncOperations(workspaceId, options),
    approveSyncOperation: (operation, input, options) => approveWorkspaceSyncOperation(workspaceId, operation, input, options),
    getEgressPolicy: (options = {}) => getEffectiveEgressPolicy({ workspaceId, signal: options.signal }).then((result) => result.data),
    getLicense: (options) => getWorkspaceLicense(workspaceId, options),
    applyLicense: (document, password, options) => applyCurrentOrganizationLicenseWithStepUp(document, password, options),
    getManualManifest,
    readManual: (documentId, manifest, options) => readManualDocument(documentId, { ...options, manifest }),
    downloadManual: (documentId, format, manifest, options) => downloadManualAsset(documentId, format, { ...options, manifest }),
    uploadSource: (file, options) => uploadSource(workspaceId, file, notebookOptions(options)),
    uploadPdf: (file, options) => uploadSource(workspaceId, file, notebookOptions(options)),
    reprocessSource: (source, options) => reprocessSource(workspaceId, source, notebookOptions(options)),
    getProcessingStatus: (processingRunId, options) => getDocumentProcessingStatus(workspaceId, processingRunId, notebookOptions(options)),
    askQuestion: (input, options) => askGroundedQuestion(workspaceId, notebookInput(input), options),
    authorizeQuestion: (input, options) => authorizeGroundedQuestion(workspaceId, notebookInput(input), options),
    citationUrl: (citation, options) => citationContentUrl(workspaceId, citation, notebookOptions(options)),
    createReport: (input, options) => createGroundedReport(workspaceId, input, notebookOptions(options)),
    listStudioOutputs: (options) => listStudioOutputs(workspaceId, notebookOptions(options)),
    listProductStudioOutputs: (options) => listProductStudioOutputs(workspaceId, notebookOptions(options)),
    createGeneration: (input, options) => createStudioGeneration(workspaceId, input, notebookOptions(options)),
    getGenerationJob: (jobId, options) => getStudioGenerationJob(workspaceId, jobId, notebookOptions(options)),
    createStudioVersion: (outputId, input, options) => createStudioVersion(workspaceId, outputId, input, notebookOptions(options)),
    listStudioVersions: (outputId, options) => listStudioVersions(workspaceId, outputId, notebookOptions(options)),
    createStudioAction: (action, input, options) => createStudioAction(workspaceId, action, input, notebookOptions(options)),
    issueStudioStepUp,
    getStudioApprovalPolicy: (options) => getStudioApprovalPolicy(workspaceId, notebookOptions(options)),
    saveStudioApprovalPolicy: (input, options) => saveStudioApprovalPolicy(workspaceId, input, notebookOptions(options)),
    issueStudioApprovalPolicyStepUp,
    withdrawStudioApprovalRequest: (requestId, versionId, options) => withdrawStudioApprovalRequest(workspaceId, requestId, versionId, notebookOptions(options)),
    listStudioApprovalNotices: (options) => listStudioApprovalNotices(workspaceId, notebookOptions(options)),
    markStudioApprovalNoticeRead: (noticeId, version, options) => markStudioApprovalNoticeRead(workspaceId, noticeId, version, notebookOptions(options)),
    issueStudioExportStepUp: (outputId, versionId, format, password, options) => issueStudioExportStepUp(workspaceId, outputId, versionId, format, password, notebookOptions(options)),
    downloadStudioExport: (outputId, versionId, format, options) => downloadStudioExport(workspaceId, outputId, versionId, format, notebookOptions(options)),
  });
}

export function ActualWorkspace({ workspaceId, notebookId, notebookTitle, adapter, processingPollOptions, onLogout,
  initialSourceVersionId = null, initialStudioOutput = null }) {
  const activeAdapter = workspaceId ? (adapter ?? createWebProductWorkspaceAdapter(workspaceId, notebookId)) : null;
  return (
    <ProductWorkspaceShell
      workspaceId={workspaceId}
      notebookTitle={notebookTitle}
      notebookShareUrl={notebookId && globalThis.location?.origin ? `${globalThis.location.origin}/notebooks/${encodeURIComponent(notebookId)}` : null}
      adapter={activeAdapter}
      initialSourceVersionId={initialSourceVersionId}
      initialStudioOutput={initialStudioOutput}
      processingPollOptions={processingPollOptions}
      providerSettings={<ProviderSettingsWorkspace workspaceId={workspaceId} embedded />}
      onLogout={onLogout}
      state={createProductWorkspaceState(workspaceId
        ? { status: "loading" }
        : { status: "unavailable", safeError: "WORKSPACE_ADAPTER_UNAVAILABLE" })}
    />
  );
}
