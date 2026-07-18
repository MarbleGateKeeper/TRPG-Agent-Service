import { useCallback, useEffect, useReducer, useRef, useState } from "react";

import {
  answerAttention as submitAttentionAnswer,
  fetchAttentionItems,
  type AttentionAnswerRequest,
} from "../api/attention.ts";
import { ApiRequestError, consumeOwnerTokenFromUrl } from "../api/client.ts";
import { fetchConversation } from "../api/conversation.ts";
import {
  isMissingDocumentNode,
  documentNodeClient,
  fetchDocumentCatalog,
  searchDocumentNodes,
} from "../api/documents.ts";
import {
  attachWorkbenchMaterialToMessage,
  deselectWorkbenchMaterial,
  registerWorkbenchUrlMaterial,
  removeWorkbenchMaterial,
  uploadWorkbenchMaterial,
} from "../api/materials.ts";
import { fetchWorkbenchReadiness, loadWorkbenchPreview } from "../api/preview.ts";
import {
  applyPatchProposal,
  fetchPatchProposals,
  fetchReviewUnits,
  mapPatchProposalViaAi,
  recordReviewUnitDecision,
  recordReviewUnitShown,
  rejectPatchProposal,
  validatePatchProposal,
} from "../api/reviews.ts";
import { sealWorkbench, type SealWorkbenchResult } from "../api/seal.ts";
import {
  pauseWorkbenchTask,
  sendWorkbenchMessage,
  type SendMessagePayload,
} from "../api/turns.ts";
import type {
  ConversationEntry,
  ConversationPage,
  DocumentNode,
  DocumentSearchPage,
  MaterialItem,
  PatchProposal,
  ProductType,
  Readiness,
  ReviewUnit,
  SourceAnchor,
  WorkbenchPreview,
} from "../types.ts";
import {
  initialDocumentState,
  invalidationForReviewDecision,
  reduceDocumentState,
  type DocumentResourceState,
} from "../components/doc/documentState.ts";
import { answeredKey, pruneAnswered } from "./answeredAttention.ts";
import { executeMaterialRemovalFlow } from "./materialRemovalFlow.ts";
import { ReadinessCache, type ReadinessReadOptions } from "./readinessCache.ts";
import { executeSealFlow } from "./sealFlow.ts";
import { useTurnPolling } from "./useTurnPolling.ts";

export interface WorkbenchSendContext {
  intent?: "discussion" | "change-request";
  sourceAnchors?: SourceAnchor[];
  selectedMaterialIds?: string[];
}

export interface WorkbenchState {
  preview: WorkbenchPreview | null;
  documentState: DocumentResourceState;
  catalog: DocumentResourceState["catalog"];
  attentionItems: DocumentResourceState["attentionItems"];
  answeredAttention: ReadonlySet<string>;
  reviewUnits: DocumentResourceState["reviewUnits"];
  patchProposals: PatchProposal[];
  conversation: ConversationPage;
  activeRootTurnId: string | null;
  sending: boolean;
  operationError: string;
  polling: ReturnType<typeof useTurnPolling>;
  loadNode: (productType: ProductType, nodeId: string) => Promise<DocumentNode | null>;
  prefetchNode: (productType: ProductType, nodeId: string) => Promise<DocumentNode>;
  searchDocuments: (productType: ProductType, query: string) => Promise<DocumentSearchPage>;
  selectDocumentProduct: (productType: ProductType) => void;
  selectDocumentViewMode: (viewMode: "reading" | "structure") => void;
  selectDocumentNode: (productType: ProductType, nodeId: string) => void;
  loadOlder: () => Promise<void>;
  sendMessage: (text: string, ctx?: WorkbenchSendContext) => Promise<void>;
  answerAttention: (
    attentionId: string,
    request: AttentionAnswerRequest,
  ) => Promise<{ rootTurnId: string; acceptedAt: string }>;
  refreshAttention: () => Promise<import("../types.ts").AttentionItem[]>;
  pauseTask: (rootTurnId: string) => Promise<void>;
  recordReviewDecision: (
    review: ReviewUnit,
    decision: "accepted" | "rejected",
    idempotencyKey?: string,
  ) => Promise<void>;
  sentShown: ReadonlySet<string>;
  markReviewShown: (unitId: string, contentHash: string) => Promise<void>;
  uploadMaterial: (file: File) => Promise<MaterialItem>;
  registerUrlMaterial: (url: string) => Promise<MaterialItem>;
  attachMaterial: (materialId: string) => Promise<void>;
  deselectMaterial: (materialId: string) => Promise<void>;
  removeMaterial: (materialId: string) => Promise<void>;
  applyPatch: (proposalId: string, productType?: ProductType) => Promise<void>;
  rejectPatch: (proposalId: string, productType?: ProductType) => Promise<void>;
  remapPatch: (proposalId: string) => Promise<void>;
  readinessFor: (productType: ProductType, options?: ReadinessReadOptions) => Promise<Readiness>;
  seal: (productType: ProductType) => Promise<SealWorkbenchResult>;
  clearOperationError: () => void;
}

const emptyConversation: ConversationPage = {
  entries: [],
  hasMore: false,
  activeTask: null,
};

export function useWorkbench(): WorkbenchState {
  const [preview, setPreview] = useState<WorkbenchPreview | null>(null);
  const [documentState, dispatchDocument] = useReducer(
    reduceDocumentState,
    undefined,
    initialDocumentState,
  );
  const [patchProposals, setPatchProposals] = useState<PatchProposal[]>([]);
  const [conversation, setConversation] = useState<ConversationPage>(emptyConversation);
  const [activeRootTurnId, setActiveRootTurnId] = useState<string | null>(null);
  const [sending, setSending] = useState(false);
  const [operationError, setOperationError] = useState("");
  const [, setAnsweredVersion] = useState(0);
  const answeredAttentionRef = useRef(new Set<string>());
  const validatingPatchIds = useRef(new Set<string>());
  const sentShownRef = useRef(new Set<string>());
  const staleNodeRefreshRef = useRef(new Set<string>());
  const readinessCache = useRef(new ReadinessCache(fetchWorkbenchReadiness));

  const applyPreview = useCallback((nextPreview: WorkbenchPreview): WorkbenchPreview => {
    readinessCache.current.replacePreview(nextPreview.readiness);
    setPreview(nextPreview);
    return nextPreview;
  }, []);

  const applyPreviewReadiness = useCallback((nextReadiness: Readiness) => {
    readinessCache.current.replacePreview(nextReadiness);
    setPreview((current) => current ? { ...current, readiness: nextReadiness } : current);
  }, []);

  const loadShell = useCallback(async (): Promise<WorkbenchPreview> => {
    const nextPreview = await loadWorkbenchPreview();
    return applyPreview(nextPreview);
  }, [applyPreview]);

  const loadConversation = useCallback(async (): Promise<ConversationPage> => {
    const nextConversation = await fetchConversation();
    setConversation(nextConversation);
    setActiveRootTurnId(nextConversation.activeTask?.rootTurnId ?? null);
    return nextConversation;
  }, []);

  const loadCatalog = useCallback(async () => {
    const catalog = await fetchDocumentCatalog();
    dispatchDocument({ type: "catalog-loaded", catalog });
    return catalog;
  }, []);

  const loadAttention = useCallback(async () => {
    const attentionItems = await fetchAttentionItems();
    answeredAttentionRef.current = pruneAnswered(answeredAttentionRef.current, attentionItems);
    setAnsweredVersion((current) => current + 1);
    dispatchDocument({ type: "attention-loaded", attentionItems });
    return attentionItems;
  }, []);

  const loadReviewUnits = useCallback(async () => {
    const reviewUnits = await fetchReviewUnits();
    dispatchDocument({ type: "review-units-loaded", reviewUnits });
    return reviewUnits;
  }, []);

  const loadPatchProposals = useCallback(async () => {
    const proposals = await fetchPatchProposals();
    setPatchProposals(proposals);
    return proposals;
  }, []);

  const loadNode = useCallback(async (productType: ProductType, nodeId: string) => {
    dispatchDocument({ type: "node-selected", productType, nodeId });
    try {
      const node = await documentNodeClient.read(productType, nodeId);
      dispatchDocument({ type: "node-loaded", productType, node });
      return node;
    } catch (error) {
      // 节点在服务端已被删除/替换(如模型消费掉候选节):outline 过期,
      // 自动刷新目录一次,让工作台回退到仍然存在的节点,而不是留着死重试。
      if (isMissingDocumentNode(error) && !staleNodeRefreshRef.current.has(nodeId)) {
        staleNodeRefreshRef.current.add(nodeId);
        try {
          await loadCatalog();
          return null;
        } catch {
          // 刷新失败则回落到普通错误展示
        }
      }
      dispatchDocument({
        type: "node-failed",
        productType,
        nodeId,
        error: errorText(error),
      });
      throw error;
    }
  }, [loadCatalog]);

  const prefetchNode = useCallback(async (productType: ProductType, nodeId: string) => {
    try {
      const node = await documentNodeClient.read(productType, nodeId);
      dispatchDocument({ type: "node-loaded", productType, node });
      return node;
    } catch (error) {
      dispatchDocument({
        type: "node-failed",
        productType,
        nodeId,
        error: errorText(error),
      });
      throw error;
    }
  }, []);

  const searchDocuments = useCallback(
    (productType: ProductType, query: string) => searchDocumentNodes(productType, query),
    [],
  );

  const selectDocumentProduct = useCallback((productType: ProductType) => {
    dispatchDocument({ type: "product-selected", productType });
  }, []);

  const selectDocumentViewMode = useCallback((viewMode: "reading" | "structure") => {
    dispatchDocument({ type: "view-mode-selected", viewMode });
  }, []);

  const selectDocumentNode = useCallback((productType: ProductType, nodeId: string) => {
    dispatchDocument({ type: "node-selected", productType, nodeId });
  }, []);

  const readinessFor = useCallback((
    productType: ProductType,
    options: ReadinessReadOptions = {},
  ): Promise<Readiness> => {
    return readinessCache.current.read(productType, options);
  }, []);

  const validateMappedProposals = useCallback(async (proposals: PatchProposal[]) => {
    const mapped = proposals.filter((proposal) => proposal.status === "mapped");
    await Promise.all(
      mapped.map(async (proposal) => {
        if (validatingPatchIds.current.has(proposal.id)) {
          return;
        }
        validatingPatchIds.current.add(proposal.id);
        try {
          await validatePatchProposal(proposal.id, proposal.productType);
        } catch {
          // The proposal remains visible for manual handling.
        } finally {
          validatingPatchIds.current.delete(proposal.id);
        }
      }),
    );
  }, []);

  const sendMessage = useCallback(async (text: string, ctx: WorkbenchSendContext = {}) => {
    const trimmed = text.trim();
    if (!trimmed) {
      return;
    }
    setSending(true);
    setOperationError("");
    const localEntry: ConversationEntry = {
      id: `local_${Date.now()}`,
      role: "author",
      text: trimmed,
      createdAt: new Date().toISOString(),
    };
    setConversation((current) => ({ ...current, entries: [...current.entries, localEntry] }));
    try {
      const payload: SendMessagePayload = {
        text: trimmed,
        intent: ctx.intent,
        sourceAnchors: ctx.sourceAnchors,
        selectedMaterialIds: ctx.selectedMaterialIds,
      };
      const accepted = await sendWorkbenchMessage(payload);
      setActiveRootTurnId(accepted.rootTurnId);
      setConversation((current) => ({
        ...current,
        entries: current.entries.map((entry) =>
          entry.id === localEntry.id
            ? { ...localEntry, rootTurnId: accepted.rootTurnId }
            : entry,
        ),
      }));
    } catch (error) {
      await recoverAfterSendFailure(
        error,
        localEntry.id,
        setConversation,
        setActiveRootTurnId,
        setOperationError,
      );
    } finally {
      setSending(false);
    }
  }, []);

  const answerAttention = useCallback(
    async (attentionId: string, request: AttentionAnswerRequest) => {
      setOperationError("");
      try {
        const accepted = await submitAttentionAnswer(attentionId, request);
        answeredAttentionRef.current.add(answeredKey(attentionId, request.expectedSourceHash));
        setAnsweredVersion((current) => current + 1);
        setActiveRootTurnId(accepted.rootTurnId);
        return accepted;
      } catch (error) {
        setOperationError(errorText(error));
        throw error;
      }
    },
    [],
  );

  const handleTerminal = useCallback(async () => {
    const [, , , , mappedCandidates] = await Promise.all([
      loadShell(),
      loadConversation(),
      loadCatalog(),
      loadAttention(),
      loadPatchProposals(),
      loadReviewUnits(),
    ]);
    const mapped = mappedCandidates.filter((proposal) => proposal.status === "mapped");
    if (mapped.length > 0) {
      await validateMappedProposals(mapped);
      await Promise.all([loadShell(), loadCatalog(), loadPatchProposals(), loadReviewUnits()]);
    }
    // SPEC A2:回合终态后仍存活的已答条目意味着模型没有消费答案,必须重新出现。
    answeredAttentionRef.current = new Set();
    setAnsweredVersion((current) => current + 1);
    setActiveRootTurnId(null);
  }, [
    loadAttention,
    loadCatalog,
    loadConversation,
    loadPatchProposals,
    loadReviewUnits,
    loadShell,
    validateMappedProposals,
  ]);

  const polling = useTurnPolling(activeRootTurnId, handleTerminal);

  const loadOlder = useCallback(async () => {
    const before = conversation.entries[0]?.id;
    if (!before || !conversation.hasMore) {
      return;
    }
    const older = await fetchConversation({ before });
    setConversation((current) => ({
      entries: dedupeEntries([...older.entries, ...current.entries]),
      hasMore: older.hasMore,
      activeTask: current.activeTask,
    }));
  }, [conversation.entries, conversation.hasMore]);

  const pauseTask = useCallback(async (rootTurnId: string) => {
    setOperationError("");
    try {
      await pauseWorkbenchTask(rootTurnId);
      setConversation((current) => ({
        ...current,
        activeTask:
          current.activeTask?.rootTurnId === rootTurnId
            ? { ...current.activeTask, status: "pausing" }
            : current.activeTask,
      }));
    } catch (error) {
      setOperationError(errorText(error));
      throw error;
    }
  }, []);

  const recordReviewDecision = useCallback(
    async (review: ReviewUnit, decision: "accepted" | "rejected", idempotencyKey?: string) => {
      setOperationError("");
      try {
        const result = await recordReviewUnitDecision({
          reviewUnitId: review.id,
          decision,
          expectedContentHash: review.currentContentHash,
          idempotencyKey: idempotencyKey ?? `review-${Date.now()}-${review.id}`,
          note: `作者在手稿工坊中选择:${decision}`,
        });
        const invalidation = invalidationForReviewDecision(result);
        documentNodeClient.invalidateMany(invalidation.nodeIds);
        dispatchDocument({ type: "nodes-invalidated", nodeIds: invalidation.nodeIds });
        applyPreviewReadiness(result.readiness);
        await Promise.all([loadCatalog(), loadReviewUnits()]);
      } catch (error) {
        setOperationError(errorText(error));
        throw error;
      }
    },
    [applyPreviewReadiness, loadCatalog, loadReviewUnits],
  );

  const markReviewShown = useCallback(
    async (unitId: string, contentHash: string) => {
      const key = `${unitId}:${contentHash}`;
      if (sentShownRef.current.has(key)) {
        return;
      }
      sentShownRef.current.add(key);
      try {
        const result = await recordReviewUnitShown(unitId, contentHash);
        dispatchDocument({ type: "review-updated", reviewUnit: result.reviewUnit });
        await loadShell();
      } catch (error) {
        if (error instanceof ApiRequestError && error.response.status === 409) {
          try {
            await loadReviewUnits();
          } catch {
            return;
          }
          return;
        }
        sentShownRef.current.delete(key);
      }
    },
    [loadReviewUnits, loadShell],
  );

  const uploadMaterial = useCallback(async (file: File): Promise<MaterialItem> => {
    return runAndRefresh(
      async () => (await uploadWorkbenchMaterial(file)).material,
      loadShell,
      setOperationError,
    );
  }, [loadShell]);

  const registerUrlMaterial = useCallback(async (url: string): Promise<MaterialItem> => {
    return runAndRefresh(
      async () => (await registerWorkbenchUrlMaterial(url)).material,
      loadShell,
      setOperationError,
    );
  }, [loadShell]);

  const attachMaterial = useCallback(async (materialId: string) => {
    await runAndRefresh(
      () => attachWorkbenchMaterialToMessage(materialId),
      loadShell,
      setOperationError,
    );
  }, [loadShell]);

  const deselectMaterial = useCallback(async (materialId: string) => {
    await runAndRefresh(
      () => deselectWorkbenchMaterial(materialId),
      loadShell,
      setOperationError,
    );
  }, [loadShell]);

  const removeMaterial = useCallback(async (materialId: string) => {
    setOperationError("");
    await executeMaterialRemovalFlow(materialId, {
      deleteMaterial: removeWorkbenchMaterial,
      applyRemoval: (removedMaterialId) => {
        setPreview((current) => current ? {
          ...current,
          materials: current.materials.filter((material) => material.id !== removedMaterialId),
        } : current);
      },
      refreshPreview: loadShell,
      recordError: (error) => setOperationError(errorText(error)),
    });
  }, [loadShell]);

  const refreshPatchResources = useCallback(async () => {
    await Promise.all([loadShell(), loadCatalog(), loadPatchProposals(), loadReviewUnits()]);
  }, [loadCatalog, loadPatchProposals, loadReviewUnits, loadShell]);

  const applyPatch = useCallback(async (proposalId: string, productType?: ProductType) => {
    await runAndRefresh(
      () => applyPatchProposal(proposalId, productType),
      refreshPatchResources,
      setOperationError,
    );
  }, [refreshPatchResources]);

  const rejectPatch = useCallback(async (proposalId: string, productType?: ProductType) => {
    await runAndRefresh(
      () => rejectPatchProposal(
        proposalId,
        "作者在手稿工坊中拒绝这条修改建议。",
        productType,
      ),
      async () => {
        await Promise.all([loadShell(), loadPatchProposals()]);
      },
      setOperationError,
    );
  }, [loadPatchProposals, loadShell]);

  const remapPatch = useCallback(async (proposalId: string) => {
    setSending(true);
    setOperationError("");
    try {
      const accepted = await mapPatchProposalViaAi(proposalId);
      setActiveRootTurnId(accepted.rootTurnId);
    } catch (error) {
      setOperationError(errorText(error));
      throw error;
    } finally {
      setSending(false);
    }
  }, []);

  const seal = useCallback(async (productType: ProductType) => {
    setOperationError("");
    return executeSealFlow(productType, {
      postSeal: sealWorkbench,
      applyPreview,
      refreshPreview: loadShell,
      recordError: (error) => setOperationError(errorText(error)),
    });
  }, [applyPreview, loadShell]);

  useEffect(() => {
    void consumeOwnerTokenFromUrl()
      .then(() => Promise.all([
        loadShell(),
        loadConversation(),
        loadCatalog(),
        loadAttention(),
        loadReviewUnits(),
        loadPatchProposals(),
      ]))
      .catch((error) => setOperationError(errorText(error)));
  }, [
    loadAttention,
    loadCatalog,
    loadConversation,
    loadPatchProposals,
    loadReviewUnits,
    loadShell,
  ]);

  return {
    preview,
    documentState,
    catalog: documentState.catalog,
    attentionItems: documentState.attentionItems,
    answeredAttention: answeredAttentionRef.current,
    reviewUnits: documentState.reviewUnits,
    patchProposals,
    conversation,
    activeRootTurnId,
    sending,
    operationError,
    polling,
    loadNode,
    prefetchNode,
    searchDocuments,
    selectDocumentProduct,
    selectDocumentViewMode,
    selectDocumentNode,
    loadOlder,
    sendMessage,
    answerAttention,
    refreshAttention: loadAttention,
    pauseTask,
    recordReviewDecision,
    sentShown: sentShownRef.current,
    markReviewShown,
    uploadMaterial,
    registerUrlMaterial,
    attachMaterial,
    deselectMaterial,
    removeMaterial,
    applyPatch,
    rejectPatch,
    remapPatch,
    readinessFor,
    seal,
    clearOperationError: () => setOperationError(""),
  };
}

async function runAndRefresh<T>(
  operation: () => Promise<T>,
  refresh: () => Promise<unknown>,
  setOperationError: React.Dispatch<React.SetStateAction<string>>,
): Promise<T> {
  setOperationError("");
  try {
    const result = await operation();
    await refresh();
    return result;
  } catch (error) {
    setOperationError(errorText(error));
    throw error;
  }
}

function dedupeEntries(entries: ConversationEntry[]): ConversationEntry[] {
  const seen = new Set<string>();
  return entries.filter((entry) => {
    if (seen.has(entry.id)) {
      return false;
    }
    seen.add(entry.id);
    return true;
  });
}

async function recoverAfterSendFailure(
  error: unknown,
  localEntryId: string,
  setConversation: React.Dispatch<React.SetStateAction<ConversationPage>>,
  setActiveRootTurnId: React.Dispatch<React.SetStateAction<string | null>>,
  setOperationError: React.Dispatch<React.SetStateAction<string>>,
) {
  const activeRootTurnId = await activeRootTurnIdFromError(error);
  try {
    const current = await fetchConversation();
    if (current.activeTask || activeRootTurnId) {
      setConversation(current);
      setActiveRootTurnId(current.activeTask?.rootTurnId ?? activeRootTurnId);
      return;
    }
  } catch {
    // Keep the local error entry when conversation recovery is unavailable.
  }
  const text = errorText(error);
  setOperationError(text);
  setConversation((current) => ({
    ...current,
    entries: current.entries.map((entry) =>
      entry.id === localEntryId
        ? {
            id: `${localEntryId}_error`,
            role: "error",
            text: text || "发送没有完成,请稍后重试。",
            createdAt: new Date().toISOString(),
          }
        : entry,
    ),
  }));
}

async function activeRootTurnIdFromError(error: unknown): Promise<string | null> {
  if (!(error instanceof ApiRequestError) || error.response.status !== 409) {
    return null;
  }
  try {
    const body = await error.response.clone().json();
    return body?.detail?.reason === "task_in_progress" &&
      typeof body.detail.activeRootTurnId === "string"
      ? body.detail.activeRootTurnId
      : null;
  } catch {
    return null;
  }
}

function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error ?? "");
}
