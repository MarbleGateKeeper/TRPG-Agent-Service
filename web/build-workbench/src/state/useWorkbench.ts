import { useCallback, useEffect, useRef, useState } from "react";
import { fetchConversation } from "../api/conversation.ts";
import { ApiRequestError } from "../api/client.ts";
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
  createPatchProposal,
  mapPatchProposalViaAi,
  recordReviewBlockDecision,
  recordReviewBlockShown,
  rejectPatchProposal,
  validatePatchProposal,
} from "../api/reviews.ts";
import { sealWorkbench } from "../api/seal.ts";
import { pauseWorkbenchTask, sendWorkbenchMessage, type SendMessagePayload } from "../api/turns.ts";
import {
  attentionRefForRequest,
  attentionReviewAction,
  pendingAttentionAfterAccepted,
  type AttentionSubmission,
} from "../components/doc/attentionModel.ts";
import type {
  AttentionItem,
  AttentionRef,
  ConversationEntry,
  MaterialItem,
  ConversationPage,
  ProductType,
  Readiness,
  ReviewDecisionLabel,
  SelectedOption,
  TaskView,
  WorkbenchPreview,
} from "../types";
import { useTurnPolling } from "./useTurnPolling.ts";

export interface WorkbenchSendContext {
  selectedReviewBlockId?: string;
  selectedPatchProposalId?: string;
  selectedMaterialIds?: string[];
  selectedOption?: SelectedOption;
  attentionRef?: AttentionRef;
}

export interface PendingAttention {
  attentionRef: AttentionRef;
  title: string;
}

export interface WorkbenchState {
  preview: WorkbenchPreview | null;
  conversation: ConversationPage;
  activeRootTurnId: string | null;
  pendingAttention: PendingAttention | null;
  sending: boolean;
  operationError: string;
  polling: ReturnType<typeof useTurnPolling>;
  loadAll: () => Promise<WorkbenchPreview>;
  loadOlder: () => Promise<void>;
  sendMessage: (text: string, ctx?: WorkbenchSendContext) => Promise<void>;
  submitAttention: (submission: AttentionSubmission) => Promise<void>;
  discussAttention: (item: AttentionItem) => void;
  reviewAttention: (
    item: AttentionItem,
    decision: Extract<ReviewDecisionLabel, "accepted" | "edited" | "rejected">,
  ) => Promise<void>;
  clearPendingAttention: () => void;
  pauseTask: (rootTurnId: string) => Promise<void>;
  recordReviewDecision: (
    reviewBlockId: string,
    decision: Extract<ReviewDecisionLabel, "accepted" | "edited" | "rejected">,
    productType?: ProductType,
  ) => Promise<void>;
  createSectionPatch: (reviewBlockId: string, authorEditedMarkdown: string, productType?: ProductType) => Promise<void>;
  uploadMaterial: (file: File) => Promise<MaterialItem>;
  registerUrlMaterial: (url: string) => Promise<MaterialItem>;
  attachMaterial: (materialId: string) => Promise<void>;
  deselectMaterial: (materialId: string) => Promise<void>;
  removeMaterial: (materialId: string) => Promise<void>;
  applyPatch: (proposalId: string, productType?: ProductType) => Promise<void>;
  rejectPatch: (proposalId: string, productType?: ProductType) => Promise<void>;
  remapPatch: (proposalId: string) => Promise<void>;
  readinessFor: (productType: ProductType) => Promise<Readiness>;
  seal: (productType: ProductType) => Promise<void>;
  clearOperationError: () => void;
}

const emptyConversation: ConversationPage = { entries: [], hasMore: false, activeTask: null };

export function useWorkbench(): WorkbenchState {
  const [preview, setPreview] = useState<WorkbenchPreview | null>(null);
  const [conversation, setConversation] = useState<ConversationPage>(emptyConversation);
  const [activeRootTurnId, setActiveRootTurnId] = useState<string | null>(null);
  const [pendingAttention, setPendingAttention] = useState<PendingAttention | null>(null);
  const [sending, setSending] = useState(false);
  const [operationError, setOperationError] = useState("");
  const validatingPatchIds = useRef(new Set<string>());
  const readinessCache = useRef(new Map<ProductType, Readiness>());

  const loadAll = useCallback(async (): Promise<WorkbenchPreview> => {
    const [nextPreview, nextConversation] = await Promise.all([loadWorkbenchPreview(), fetchConversation()]);
    readinessCache.current.clear();
    readinessCache.current.set(nextPreview.readiness.productType, nextPreview.readiness);
    setPreview(nextPreview);
    setConversation(nextConversation);
    setActiveRootTurnId(nextConversation.activeTask?.rootTurnId ?? null);
    setPendingAttention((current) => {
      if (current && nextPreview.attentionItems.some((item) => item.sourceRef.id === current.attentionRef.id)) {
        return current;
      }
      return pendingAttentionFrom(nextPreview, nextConversation);
    });
    return nextPreview;
  }, []);

  const readinessFor = useCallback(async (productType: ProductType): Promise<Readiness> => {
    const cached = readinessCache.current.get(productType);
    if (cached) {
      return cached;
    }
    const nextReadiness = await fetchWorkbenchReadiness(productType);
    readinessCache.current.set(productType, nextReadiness);
    return nextReadiness;
  }, []);

  const validateMappedProposals = useCallback(async (nextPreview: WorkbenchPreview) => {
    const mapped = nextPreview.ledgers.patchProposals.filter((proposal) => proposal.status === "mapped");
    if (mapped.length === 0) {
      return;
    }

    await Promise.all(
      mapped.map(async (proposal) => {
        if (validatingPatchIds.current.has(proposal.id)) {
          return;
        }
        validatingPatchIds.current.add(proposal.id);
        try {
          await validatePatchProposal(proposal.id, proposal.productType);
        } catch {
          // The proposal remains visible in C4 SealTab for manual handling.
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
    setConversation((current) => ({
      ...current,
      entries: [...current.entries, localEntry],
    }));

    try {
      const attentionRef = attentionRefForRequest(ctx.attentionRef, pendingAttention);
      const payload: SendMessagePayload = {
        text: trimmed,
        selectedReviewBlockId: ctx.selectedReviewBlockId,
        selectedPatchProposalId: ctx.selectedPatchProposalId,
        selectedMaterialIds: ctx.selectedMaterialIds,
        selectedOption: ctx.selectedOption,
        attentionRef,
      };
      const accepted = await sendWorkbenchMessage(payload);
      setPendingAttention((current) => pendingAttentionAfterAccepted(current, attentionRef));
      setActiveRootTurnId(accepted.rootTurnId);
      setConversation((current) => ({
        ...current,
        entries: current.entries.map((entry) =>
          entry.id === localEntry.id ? { ...localEntry, rootTurnId: accepted.rootTurnId } : entry,
        ),
      }));
    } catch (error) {
      await recoverAfterSendFailure(error, localEntry.id, setConversation, setActiveRootTurnId, setOperationError);
    } finally {
      setSending(false);
    }
  }, [pendingAttention]);

  const submitAttention = useCallback(
    async (submission: AttentionSubmission) => {
      await sendMessage(submission.text, {
        selectedOption: submission.selectedOption,
        attentionRef: submission.attentionRef,
      });
    },
    [sendMessage],
  );

  const discussAttention = useCallback((item: AttentionItem) => {
    setPendingAttention({ attentionRef: item.sourceRef, title: item.title });
  }, []);

  const clearPendingAttention = useCallback(() => {
    setPendingAttention(null);
  }, []);

  const handleTerminal = useCallback(
    async (_task: TaskView) => {
      const nextPreview = await loadAll();
      await validateMappedProposals(nextPreview);
      await loadAll();
      setActiveRootTurnId(null);
    },
    [loadAll, validateMappedProposals],
  );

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
        activeTask: current.activeTask?.rootTurnId === rootTurnId
          ? { ...current.activeTask, status: "pausing" }
          : current.activeTask,
      }));
    } catch (error) {
      setOperationError(error instanceof Error ? error.message : String(error ?? ""));
      throw error;
    }
  }, []);

  const recordReviewDecision = useCallback(
    async (
      reviewBlockId: string,
      decision: Extract<ReviewDecisionLabel, "accepted" | "edited" | "rejected">,
      productType?: ProductType,
    ) => {
      setOperationError("");
      try {
        await recordReviewBlockShown(reviewBlockId, productType);
        await recordReviewBlockDecision({
          reviewBlockId,
          decision,
          note: `作者在手稿工坊中选择:${decision}`,
          productType,
        });
        await loadAll();
      } catch (error) {
        setOperationError(error instanceof Error ? error.message : String(error ?? ""));
        throw error;
      }
    },
    [loadAll],
  );

  const reviewAttention = useCallback(
    async (
      item: AttentionItem,
      decision: Extract<ReviewDecisionLabel, "accepted" | "edited" | "rejected">,
    ) => {
      const action = attentionReviewAction(item, decision);
      await recordReviewDecision(action.reviewBlockId, decision, item.productType);
    },
    [recordReviewDecision],
  );

  const createSectionPatch = useCallback(
    async (reviewBlockId: string, authorEditedMarkdown: string, productType?: ProductType) => {
      const trimmed = authorEditedMarkdown.trim();
      if (!trimmed) {
        return;
      }
      setOperationError("");
      setSending(true);
      try {
        await recordReviewBlockShown(reviewBlockId, productType);
        const created = await createPatchProposal({ reviewBlockId, authorEditedMarkdown: trimmed, productType });
        const proposalId = created.proposal.id;
        const accepted = await mapPatchProposalViaAi(proposalId);
        setActiveRootTurnId(accepted.rootTurnId);
        await loadAll();
      } catch (error) {
        setOperationError(error instanceof Error ? error.message : String(error ?? ""));
        throw error;
      } finally {
        setSending(false);
      }
    },
    [loadAll],
  );

  const uploadMaterial = useCallback(
    async (file: File): Promise<MaterialItem> => {
      setOperationError("");
      try {
        const result = await uploadWorkbenchMaterial(file);
        await loadAll();
        return result.material;
      } catch (error) {
        setOperationError(error instanceof Error ? error.message : String(error ?? ""));
        throw error;
      }
    },
    [loadAll],
  );

  const registerUrlMaterial = useCallback(
    async (url: string): Promise<MaterialItem> => {
      setOperationError("");
      try {
        const result = await registerWorkbenchUrlMaterial(url);
        await loadAll();
        return result.material;
      } catch (error) {
        setOperationError(error instanceof Error ? error.message : String(error ?? ""));
        throw error;
      }
    },
    [loadAll],
  );

  const attachMaterial = useCallback(
    async (materialId: string) => {
      setOperationError("");
      try {
        await attachWorkbenchMaterialToMessage(materialId);
        await loadAll();
      } catch (error) {
        setOperationError(error instanceof Error ? error.message : String(error ?? ""));
        throw error;
      }
    },
    [loadAll],
  );

  const deselectMaterial = useCallback(
    async (materialId: string) => {
      setOperationError("");
      try {
        await deselectWorkbenchMaterial(materialId);
        await loadAll();
      } catch (error) {
        setOperationError(error instanceof Error ? error.message : String(error ?? ""));
        throw error;
      }
    },
    [loadAll],
  );

  const removeMaterial = useCallback(
    async (materialId: string) => {
      setOperationError("");
      try {
        await removeWorkbenchMaterial(materialId);
        await loadAll();
      } catch (error) {
        setOperationError(error instanceof Error ? error.message : String(error ?? ""));
        throw error;
      }
    },
    [loadAll],
  );

  const applyPatch = useCallback(
    async (proposalId: string, productType?: ProductType) => {
      setOperationError("");
      try {
        await applyPatchProposal(proposalId, productType);
        await loadAll();
      } catch (error) {
        setOperationError(error instanceof Error ? error.message : String(error ?? ""));
        throw error;
      }
    },
    [loadAll],
  );

  const rejectPatch = useCallback(
    async (proposalId: string, productType?: ProductType) => {
      setOperationError("");
      try {
        await rejectPatchProposal(proposalId, "作者在手稿工坊中拒绝这条修改建议。", productType);
        await loadAll();
      } catch (error) {
        setOperationError(error instanceof Error ? error.message : String(error ?? ""));
        throw error;
      }
    },
    [loadAll],
  );

  const remapPatch = useCallback(
    async (proposalId: string) => {
      setOperationError("");
      setSending(true);
      try {
        const accepted = await mapPatchProposalViaAi(proposalId);
        setActiveRootTurnId(accepted.rootTurnId);
        await loadAll();
      } catch (error) {
        setOperationError(error instanceof Error ? error.message : String(error ?? ""));
        throw error;
      } finally {
        setSending(false);
      }
    },
    [loadAll],
  );

  const seal = useCallback(
    async (productType: ProductType) => {
      setOperationError("");
      try {
        await sealWorkbench(productType);
        await loadAll();
      } catch (error) {
        setOperationError(error instanceof Error ? error.message : String(error ?? ""));
        throw error;
      }
    },
    [loadAll],
  );

  useEffect(() => {
    void loadAll().catch((error) => {
      setOperationError(error instanceof Error ? error.message : String(error ?? ""));
    });
  }, [loadAll]);

  return {
    preview,
    conversation,
    activeRootTurnId,
    pendingAttention,
    sending,
    operationError,
    polling,
    loadAll,
    loadOlder,
    sendMessage,
    submitAttention,
    discussAttention,
    reviewAttention,
    clearPendingAttention,
    pauseTask,
    recordReviewDecision,
    createSectionPatch,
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

function pendingAttentionFrom(
  preview: WorkbenchPreview,
  conversation: ConversationPage,
): PendingAttention | null {
  for (let index = conversation.entries.length - 1; index >= 0; index -= 1) {
    const entry = conversation.entries[index];
    if (entry.role !== "assistant" || !entry.attentionRef) {
      continue;
    }
    const item = preview.attentionItems.find((candidate) => candidate.sourceRef.id === entry.attentionRef?.id);
    if (item) {
      return { attentionRef: item.sourceRef, title: item.title };
    }
  }
  return null;
}

function dedupeEntries(entries: ConversationEntry[]): ConversationEntry[] {
  const seen = new Set<string>();
  const deduped: ConversationEntry[] = [];
  for (const entry of entries) {
    if (seen.has(entry.id)) {
      continue;
    }
    seen.add(entry.id);
    deduped.push(entry);
  }
  return deduped;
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
    // Keep the local error entry below when conversation recovery is unavailable.
  }

  const text = error instanceof Error ? error.message : String(error ?? "");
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
    const detail = body?.detail;
    if (detail?.reason === "task_in_progress" && typeof detail.activeRootTurnId === "string") {
      return detail.activeRootTurnId;
    }
  } catch {
    return null;
  }
  return null;
}
