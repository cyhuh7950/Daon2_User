import { parseSheetCell, parseImageRegion } from "./product-workspace-model.js";
import { citationKeys, validCitationDocumentName } from "./answer-presentation.js";
import { parseDocxBlock } from "./shared-docx-block.js";
import { parsePptxBlock } from "./shared-pptx-block.js";
import { parseOfficePage } from "./shared-office-page.js";
import { parseAudioSegment } from "./shared-audio-segment.js";
const SAFE_ID = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,255}$/u;
const CONTEXT_KEYS = Object.freeze([
  "notebook_id", "sources", "knowledge_context_ids", "conversation_thread_ids",
  "studio_output_ids", "output_version_ids", "generation_settings_ids",
  "source_deletion_requests",
  "conversation",
]);

function exact(value, keys) {
  if (!value || typeof value !== "object" || Array.isArray(value)) return false;
  const actual = Object.keys(value).sort();
  const expected = [...keys].sort();
  return actual.length === expected.length && actual.every((key, index) => key === expected[index]);
}

function safeId(value) {
  return typeof value === "string" && SAFE_ID.test(value);
}

function safeIds(value) {
  return Array.isArray(value) && value.length <= 1_000
    && new Set(value).size === value.length && value.every(safeId);
}

function validCitation(value) {
  return exact(value, citationKeys(value)) && validCitationDocumentName(value)
    && ["citation_id", "source_id", "source_version_id", "evidence_span_id", "context_item_id"].every((key) => safeId(value[key]))
    && Number.isSafeInteger(value.page) && value.page >= 1
    && ["raw_source", "daon_knowledge", "mcp_daon_rag", "mcp_external"].includes(value.origin)
    && exact(value.locator, ["kind", "value"])
    && ["page", "section", "image_region", "sheet_cell", "docx_block", "pptx_block", "audio_segment", "pptx_slide", "docx_part"].includes(value.locator.kind)
    && typeof value.locator.value === "string" && value.locator.value.length >= 1
    && value.locator.value.length <= 255
    && (value.locator.kind !== "page" || value.locator.value === String(value.page))
    && (value.locator.kind !== "image_region" || parseImageRegion(value.locator.value) !== null)
    && (value.locator.kind !== "sheet_cell" || parseSheetCell(value.locator.value) !== null)
    && (value.locator.kind !== "docx_block" || parseDocxBlock(value.locator.value) !== null)
    && (value.locator.kind !== "pptx_block" || parsePptxBlock(value.locator.value) !== null)
    && (!["pptx_slide", "docx_part"].includes(value.locator.kind) || parseOfficePage(value.locator.kind, value.locator.value) === value.page)
    && (value.locator.kind !== "audio_segment" || parseAudioSegment(value.locator.value) !== null)
    && (!isCanonicalTextSectionCitation(value) || (
      value.source_version_id === `sv-${value.source_id.slice("src-".length)}`
      && value.page === 1 && /^span-[0-9a-f]{32}$/u.test(value.evidence_span_id)
      && value.locator.value === value.evidence_span_id
    ));
}

function projectCitation(value) {
  return Object.freeze({
    citation_id: value.citation_id, source_id: value.source_id,
    source_version_id: value.source_version_id, evidence_span_id: value.evidence_span_id,
    page: value.page, origin: value.origin, context_item_id: value.context_item_id,
    locator: Object.freeze({ kind: value.locator.kind, value: value.locator.value }),
    ...("document_name" in value ? { document_name: value.document_name } : {}),
  });
}

function isWebsiteSectionCitation(citation) {
  return citation.origin === "raw_source" && citation.locator.kind === "section"
    && /^web-source-[0-9a-f]{32}$/u.test(citation.source_id)
    && /^web-version-[0-9a-f]{32}$/u.test(citation.source_version_id);
}

function isLawSectionCitation(citation) {
  return citation.origin === 'raw_source' && citation.locator.kind === 'section'
    && /^law-source-[0-9a-f]{32}$/u.test(citation.source_id);
}

function isCanonicalTextSectionCitation(citation) {
  // The DTO has no chunk/text. Validate its canonical shape and binding here;
  // the existing content endpoint remains the authority for RLS and originals.
  return citation.origin === "raw_source" && citation.locator.kind === "section"
    && /^src-[0-9a-f]{32}$/u.test(citation.source_id);
}

export function projectNotebookSelectedContext(value) {
  const conversationValid = value?.conversation === null || (
    Array.isArray(value?.conversation_thread_ids)
    && value.conversation_thread_ids.length > 0
    && validConversation(value?.conversation, value?.conversation_thread_ids?.[0])
  );
  const valid = exact(value, CONTEXT_KEYS)
    && safeId(value.notebook_id)
    && Array.isArray(value.sources) && value.sources.length <= 1_000
    && value.sources.every((item) => exact(item, ["source_id", "source_version_id"])
      && safeId(item.source_id) && safeId(item.source_version_id))
    && new Set(value.sources.map((item) => `${item.source_id}\u0000${item.source_version_id}`)).size === value.sources.length
    && safeIds(value.knowledge_context_ids)
    && safeIds(value.conversation_thread_ids)
    && safeIds(value.studio_output_ids)
    && safeIds(value.output_version_ids)
    && safeIds(value.generation_settings_ids)
    && Array.isArray(value.source_deletion_requests) && value.source_deletion_requests.length <= 1_000
    && value.source_deletion_requests.every((item) => exact(item, ["request_id", "source_id", "state", "version", "grace_until", "legal_hold_active"])
      && safeId(item.request_id) && safeId(item.source_id)
      && ["grace_period", "blocked_by_hold", "awaiting_ack", "cleanup_pending", "failed", "purged"].includes(item.state)
      && Number.isSafeInteger(item.version) && item.version >= 1
      && typeof item.grace_until === "string" && Number.isFinite(Date.parse(item.grace_until))
      && typeof item.legal_hold_active === "boolean")
    && conversationValid
    && (value.conversation === null || value.conversation.answer.citations.every(citation =>
      !(["page", "docx_block", "pptx_block", "audio_segment", "pptx_slide", "docx_part"].includes(citation.locator.kind) || isWebsiteSectionCitation(citation) || isCanonicalTextSectionCitation(citation) || isLawSectionCitation(citation)) || citation.origin !== "raw_source"
      || (citation.context_item_id === citation.source_id
        && (!isWebsiteSectionCitation(citation) || citation.source_version_id === `web-version-${citation.source_id.slice("web-source-".length)}`)
        && (!isLawSectionCitation(citation) || (citation.source_version_id === `law-version-${citation.source_id.slice('law-source-'.length)}`
          && citation.page === 1 && /^law-span-[0-9a-f]{32}$/u.test(citation.evidence_span_id) && citation.locator.value === citation.evidence_span_id))
        && value.sources.some(source =>
        source.source_id === citation.source_id && source.source_version_id === citation.source_version_id))))
    && (value.conversation === null || value.conversation_thread_ids.length > 0);
  if (!valid) throw new Error("NOTEBOOK_CONTEXT_INVALID");
  return Object.freeze({
    notebook_id: value.notebook_id,
    sources: Object.freeze(value.sources.map((item) => Object.freeze({ ...item }))),
    knowledge_context_ids: Object.freeze([...value.knowledge_context_ids]),
    conversation_thread_ids: Object.freeze([...value.conversation_thread_ids]),
    studio_output_ids: Object.freeze([...value.studio_output_ids]),
    output_version_ids: Object.freeze([...value.output_version_ids]),
    generation_settings_ids: Object.freeze([...value.generation_settings_ids]),
    source_deletion_requests: Object.freeze(value.source_deletion_requests.map((item) => Object.freeze({ ...item }))),
    conversation: value.conversation === null ? null : Object.freeze({
      conversation_thread_id: value.conversation.conversation_thread_id,
      answer: Object.freeze({
        run_id: value.conversation.answer.run_id,
        run_result_id: value.conversation.answer.run_result_id,
        answer: value.conversation.answer.answer,
        insufficient: value.conversation.answer.insufficient,
        citations: Object.freeze(value.conversation.answer.citations.map(projectCitation)),
      }),
    }),
  });
}

function validConversation(value, expectedId) {
  return exact(value, ["conversation_thread_id", "answer"])
    && value.conversation_thread_id === expectedId
    && exact(value.answer, ["run_id", "run_result_id", "answer", "insufficient", "citations"])
    && safeId(value.answer.run_id) && safeId(value.answer.run_result_id)
    && typeof value.answer.answer === "string" && value.answer.answer.length >= 1
    && value.answer.answer.length <= 8_000 && typeof value.answer.insufficient === "boolean"
    && Array.isArray(value.answer.citations) && value.answer.citations.length <= 20
    && value.answer.citations.every(validCitation);
}

export function createNotebookContextWorkspaceAdapter(baseAdapter, inputContext) {
  if (!baseAdapter || typeof baseAdapter !== "object") throw new Error("NOTEBOOK_CONTEXT_ADAPTER_INVALID");
  const context = projectNotebookSelectedContext(inputContext);
  const bindingEtag = inputContext?.bindingEtag;
  if (bindingEtag !== undefined && (typeof bindingEtag !== "string" || !/^"notebook-binding:[1-9][0-9]*"$/u.test(bindingEtag))) {
    throw new Error("NOTEBOOK_CONTEXT_ADAPTER_INVALID");
  }
  const studioIds = new Set(context.studio_output_ids);
  const outputVersionIds = new Set(context.output_version_ids);

  const listSources = async (options) => {
    if (typeof baseAdapter.listSources !== "function") throw new Error("NOTEBOOK_CONTEXT_SOURCE_UNAVAILABLE");
    const values = await baseAdapter.listSources({ ...options, notebookId: context.notebook_id });
    if (!Array.isArray(values)) throw new Error("NOTEBOOK_CONTEXT_SOURCE_INVALID");
    // The server endpoint is already scoped to this Notebook. Do not filter
    // against the context snapshot: uploads and unbinds change the binding
    // after the initial context response has been loaded.
    return values;
  };

  const listKnowledgePackages = async (options) => {
    if (typeof baseAdapter.resolveKnowledgeContext !== "function" && typeof baseAdapter.listKnowledgePackages === "function") {
      // Without a per-Notebook resolver the list is the Workspace catalog the
      // server already authorized. A binding is created only when a package is
      // selected for a question, so it cannot be a precondition for listing.
      const values = await baseAdapter.listKnowledgePackages(options);
      if (!Array.isArray(values)) throw new Error("NOTEBOOK_CONTEXT_KNOWLEDGE_INVALID");
      return values;
    }
    if (!context.knowledge_context_ids.length) return [];
    if (typeof baseAdapter.resolveKnowledgeContext !== "function" || typeof baseAdapter.listKnowledgePackages !== "function") {
      throw new Error("NOTEBOOK_CONTEXT_KNOWLEDGE_UNAVAILABLE");
    }
    const packageIds = new Set();
    for (const contextId of context.knowledge_context_ids) {
      const resolved = await baseAdapter.resolveKnowledgeContext(contextId, options);
      if (!exact(resolved, ["package_ids"]) || !safeIds(resolved.package_ids)) throw new Error("NOTEBOOK_CONTEXT_KNOWLEDGE_INVALID");
      for (const packageId of resolved.package_ids) packageIds.add(packageId);
    }
    const values = await baseAdapter.listKnowledgePackages(options);
    if (!Array.isArray(values)) throw new Error("NOTEBOOK_CONTEXT_KNOWLEDGE_INVALID");
    return values.filter((item) => packageIds.has(item?.package_id));
  };

  const loadNotebookConversation = async (options) => {
    if (context.conversation === null || context.conversation_thread_ids.length !== 1) return null;
    const answer = context.conversation.answer;
    const withContentUrls = (citation) => ["page", "image_region", "sheet_cell", "docx_block", "pptx_block", "audio_segment", "pptx_slide", "docx_part"].includes(citation.locator.kind)
      || isWebsiteSectionCitation(citation) || isCanonicalTextSectionCitation(citation) || isLawSectionCitation(citation);
    if (!answer.citations.some(withContentUrls)) return answer;
    return { ...answer, citations: answer.citations.map((citation) => withContentUrls(citation)
      ? { ...citation, content_url: baseAdapter.citationUrl(citation, { notebookId: context.notebook_id }) }
      : citation) };
  };

  const filterOutputs = (values) => {
    if (!Array.isArray(values)) throw new Error("NOTEBOOK_CONTEXT_OUTPUT_INVALID");
    return values.filter((item) => studioIds.has(item?.studio_output_id) && outputVersionIds.has(item?.output_version_id));
  };
  const listStudioOutputs = async (options) => {
    if (!studioIds.size && !outputVersionIds.size) return [];
    if (typeof baseAdapter.listStudioOutputs !== "function") throw new Error("NOTEBOOK_CONTEXT_OUTPUT_UNAVAILABLE");
    const values = await baseAdapter.listStudioOutputs({ ...options, notebookId: context.notebook_id });
    return Array.isArray(values) ? filterOutputs(values) : { ...values, outputs: filterOutputs(values?.outputs) };
  };
  const listProductStudioOutputs = async (options) => {
    if (typeof baseAdapter.listProductStudioOutputs !== "function") {
      throw new Error("NOTEBOOK_CONTEXT_OUTPUT_UNAVAILABLE");
    }
    const value = await baseAdapter.listProductStudioOutputs({
      ...options, notebookId: context.notebook_id,
    });
    if (!value || typeof value !== "object" || Array.isArray(value)
        || !Array.isArray(value.outputs) || !Array.isArray(value.studioLocks)) {
      throw new Error("NOTEBOOK_CONTEXT_OUTPUT_INVALID");
    }
    // The API query is already scoped by notebookId. Do not filter against
    // studioIds/outputVersionIds from the context snapshot: a generation can
    // complete after this context was loaded, so that snapshot may be stale.
    return { outputs: [...value.outputs], studioLocks: [...value.studioLocks] };
  };

  const adapter = {
    ...baseAdapter,
    notebookContext: context,
    searchOpenLaw: typeof baseAdapter.searchOpenLaw === 'function'
      ? (input,options) => baseAdapter.searchOpenLaw(input,{...options,notebookId:context.notebook_id}) : undefined,
    previewOpenLaw: typeof baseAdapter.previewOpenLaw === 'function'
      ? (input,options) => baseAdapter.previewOpenLaw(input,{...options,notebookId:context.notebook_id}) : undefined,
    importOpenLaw: typeof baseAdapter.importOpenLaw === 'function'
      ? (input,options) => baseAdapter.importOpenLaw(input,{...options,notebookId:context.notebook_id}) : undefined,
    getOpenLawSnapshot: typeof baseAdapter.getOpenLawSnapshot === 'function'
      ? (version,options) => baseAdapter.getOpenLawSnapshot(version,{...options,notebookId:context.notebook_id}) : undefined,
    getOpenLawCitation: typeof baseAdapter.getOpenLawCitation === 'function'
      ? (citation,options) => baseAdapter.getOpenLawCitation(citation,{...options,notebookId:context.notebook_id}) : undefined,
    generationSettingsIds: [...context.generation_settings_ids],
    listSources,
    importWebsite: typeof baseAdapter.importWebsite === 'function'
      ? (input,options) => baseAdapter.importWebsite(input,{...options,notebookId:context.notebook_id}) : undefined,
    getWebsiteSnapshot: typeof baseAdapter.getWebsiteSnapshot === 'function'
      ? (version,options) => baseAdapter.getWebsiteSnapshot(version,{...options,notebookId:context.notebook_id}) : undefined,
    listSourceDeletionRequests: typeof baseAdapter.listSourceDeletionRequests === "function"
      ? (options) => baseAdapter.listSourceDeletionRequests({ ...options, notebookId: context.notebook_id })
      : async () => context.source_deletion_requests.map((item) => ({ ...item })),
    unbindSource: typeof baseAdapter.unbindSource === "function"
      ? (source, options = {}) => baseAdapter.unbindSource(source, {
        ...options,
        notebookId: context.notebook_id,
        bindingEtag: options.bindingEtag ?? context.bindingEtag,
      })
      : undefined,
    requestSourceDeletion: typeof baseAdapter.requestSourceDeletion === "function"
      ? (source, options) => baseAdapter.requestSourceDeletion(source, { ...options, notebookId: context.notebook_id })
      : undefined,
    getSourceDeletionRequest: typeof baseAdapter.getSourceDeletionRequest === "function"
      ? (requestId, options) => baseAdapter.getSourceDeletionRequest(requestId, options)
      : undefined,
    cancelSourceDeletionRequest: typeof baseAdapter.cancelSourceDeletionRequest === "function"
      ? (requestId, options) => baseAdapter.cancelSourceDeletionRequest(requestId, options)
      : undefined,
    listKnowledgePackages,
    getNotebookKnowledgeScopes: typeof baseAdapter.getNotebookKnowledgeScopes === "function"
      ? (options) => baseAdapter.getNotebookKnowledgeScopes({ ...options, notebookId: context.notebook_id })
      : undefined,
    getNotebookKnowledgeStatus: typeof baseAdapter.getNotebookKnowledgeStatus === "function"
      ? (options) => baseAdapter.getNotebookKnowledgeStatus({ ...options, notebookId: context.notebook_id })
      : undefined,
    saveNotebookKnowledgeScopes: typeof baseAdapter.saveNotebookKnowledgeScopes === "function"
      ? (items, options) => baseAdapter.saveNotebookKnowledgeScopes(items, { ...options, notebookId: context.notebook_id })
      : undefined,
    loadNotebookConversation,
    listStudioOutputs,
    listProductStudioOutputs: typeof baseAdapter.listProductStudioOutputs === "function"
      ? listProductStudioOutputs
      : undefined,
    createReport: typeof baseAdapter.createReport === "function"
      ? (input, options) => baseAdapter.createReport(input, { ...options, notebookId: context.notebook_id })
      : undefined,
    uploadSource: typeof baseAdapter.uploadSource === "function"
      ? (file, options) => baseAdapter.uploadSource(file, { ...options, notebookId: context.notebook_id })
      : typeof baseAdapter.uploadPdf === "function"
        ? (file, options) => baseAdapter.uploadPdf(file, { ...options, notebookId: context.notebook_id })
        : undefined,
    uploadPdf: typeof baseAdapter.uploadSource === "function"
      ? (file, options) => baseAdapter.uploadSource(file, { ...options, notebookId: context.notebook_id })
      : typeof baseAdapter.uploadPdf === "function"
        ? (file, options) => baseAdapter.uploadPdf(file, { ...options, notebookId: context.notebook_id })
        : undefined,
    getProcessingStatus: typeof baseAdapter.getProcessingStatus === "function"
      ? (processingRunId, options) => baseAdapter.getProcessingStatus(processingRunId, { ...options, notebookId: context.notebook_id })
      : undefined,
    citationUrl: typeof baseAdapter.citationUrl === "function"
      ? (citation) => baseAdapter.citationUrl(citation, { notebookId: context.notebook_id })
      : undefined,
    askQuestion: typeof baseAdapter.askQuestion === "function"
      ? (input, options) => baseAdapter.askQuestion({ ...input, notebookId: context.notebook_id }, options)
      : undefined,
    authorizeQuestion: typeof baseAdapter.authorizeQuestion === "function"
      ? (input, options) => baseAdapter.authorizeQuestion({ ...input, notebookId: context.notebook_id }, options)
      : undefined,
    createGeneration: typeof baseAdapter.createGeneration === "function"
      ? (input, options) => baseAdapter.createGeneration(input, { ...options, notebookId: context.notebook_id })
      : undefined,
    createStudioVersion: typeof baseAdapter.createStudioVersion === "function"
      ? (outputId, input, options) => baseAdapter.createStudioVersion(outputId, input, { ...options, notebookId: context.notebook_id })
      : undefined,
    listStudioVersions: typeof baseAdapter.listStudioVersions === "function"
      ? (outputId, options) => baseAdapter.listStudioVersions(outputId, { ...options, notebookId: context.notebook_id })
      : undefined,
    createStudioAction: typeof baseAdapter.createStudioAction === "function"
      ? (action, input, options) => baseAdapter.createStudioAction(action, input, { ...options, notebookId: context.notebook_id })
      : undefined,
    getStudioApprovalPolicy: typeof baseAdapter.getStudioApprovalPolicy === "function"
      ? options => baseAdapter.getStudioApprovalPolicy({ ...options, notebookId: context.notebook_id }) : undefined,
    saveStudioApprovalPolicy: typeof baseAdapter.saveStudioApprovalPolicy === "function"
      ? (input, options) => baseAdapter.saveStudioApprovalPolicy(input, { ...options, notebookId: context.notebook_id }) : undefined,
    issueStudioApprovalPolicyStepUp: typeof baseAdapter.issueStudioApprovalPolicyStepUp === "function"
      ? (target, password, options) => baseAdapter.issueStudioApprovalPolicyStepUp(target, password, { ...options, notebookId: context.notebook_id }) : undefined,
    withdrawStudioApprovalRequest: typeof baseAdapter.withdrawStudioApprovalRequest === "function"
      ? (requestId, versionId, options) => baseAdapter.withdrawStudioApprovalRequest(requestId, versionId, { ...options, notebookId: context.notebook_id }) : undefined,
    listStudioApprovalNotices: typeof baseAdapter.listStudioApprovalNotices === "function"
      ? options => baseAdapter.listStudioApprovalNotices({ ...options, notebookId: context.notebook_id }) : undefined,
    markStudioApprovalNoticeRead: typeof baseAdapter.markStudioApprovalNoticeRead === "function"
      ? (noticeId, version, options) => baseAdapter.markStudioApprovalNoticeRead(noticeId, version, { ...options, notebookId: context.notebook_id }) : undefined,
    downloadStudioExport: typeof baseAdapter.downloadStudioExport === "function"
      ? (outputId, versionId, format, options) => baseAdapter.downloadStudioExport(outputId, versionId, format, { ...options, notebookId: context.notebook_id })
      : undefined,
  };
  if (bindingEtag !== undefined) Object.defineProperty(adapter, "bindingEtag", { enumerable: false, value: bindingEtag });
  return Object.freeze(adapter);
}
