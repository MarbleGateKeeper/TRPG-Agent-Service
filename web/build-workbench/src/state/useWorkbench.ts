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
import { sendWorkbenchMessage, type SendMessagePayload } from "../api/turns.ts";
import type {
  ConversationEntry,
  MaterialItem,
  ConversationPage,
  ProductType,
  Readiness,
  ReviewDecisionLabel,
  SelectedOption,
  TurnView,
  WorkbenchPreview,
} from "../types";
import {
  AUTO_CONTINUE_MESSAGE,
  AUTO_CONTINUE_STORAGE_KEY,
  shouldAutoContinue,
} from "./autoContinue.ts";
import { useTurnPolling } from "./useTurnPolling.ts";

export interface WorkbenchSendContext {
  selectedReviewBlockId?: string;
  selectedPatchProposalId?: string;
  selectedMaterialIds?: string[];
  selectedOption?: SelectedOption;
}

export interface WorkbenchState {
  preview: WorkbenchPreview | null;
  conversation: ConversationPage;
  activeTurnId: string | null;
  sending: boolean;
  operationError: string;
  autoContinueEnabled: boolean;
  autoContinueActive: boolean;
  autoContinueRounds: number;
  polling: ReturnType<typeof useTurnPolling>;
  loadAll: () => Promise<WorkbenchPreview>;
  loadOlder: () => Promise<void>;
  sendMessage: (text: string, ctx?: WorkbenchSendContext) => Promise<void>;
  setAutoContinueEnabled: (enabled: boolean) => void;
  pauseAutoContinue: () => void;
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

const emptyConversation: ConversationPage = { entries: [], hasMore: false, activeTurn: null };

export function useWorkbench(): WorkbenchState {
  const [preview, setPreview] = useState<WorkbenchPreview | null>(null);
  const [conversation, setConversation] = useState<ConversationPage>(emptyConversation);
  const [activeTurnId, setActiveTurnId] = useState<string | null>(null);
  const [sending, setSending] = useState(false);
  const [operationError, setOperationError] = useState("");
  const [autoContinueEnabled, setAutoContinueEnabledState] = useState(readAutoContinuePreference);
  const [autoContinueActive, setAutoContinueActive] = useState(false);
  const [autoContinueRounds, setAutoContinueRounds] = useState(0);
  const validatingPatchIds = useRef(new Set<string>());
  const readinessCache = useRef(new Map<ProductType, Readiness>());
  const autoContinueEnabledRef = useRef(autoContinueEnabled);
  const autoContinueRoundsRef = useRef(0);

  const setAutoContinueRoundsValue = useCallback((rounds: number) => {
    autoContinueRoundsRef.current = rounds;
    setAutoContinueRounds(rounds);
  }, []);

  const stopAutoContinueChain = useCallback(() => {
    setAutoContinueActive(false);
    setAutoContinueRoundsValue(0);
  }, [setAutoContinueRoundsValue]);

  const setAutoContinueEnabled = useCallback(
    (enabled: boolean) => {
      autoContinueEnabledRef.current = enabled;
      setAutoContinueEnabledState(enabled);
      writeAutoContinuePreference(enabled);
      if (!enabled) {
        stopAutoContinueChain();
      }
    },
    [stopAutoContinueChain],
  );

  const pauseAutoContinue = useCallback(() => {
    setAutoContinueEnabled(false);
  }, [setAutoContinueEnabled]);

  const loadAll = useCallback(async (): Promise<WorkbenchPreview> => {
    const [nextPreview, nextConversation] = await Promise.all([loadWorkbenchPreview(), fetchConversation()]);
    readinessCache.current.clear();
    readinessCache.current.set(nextPreview.readiness.productType, nextPreview.readiness);
    setPreview(nextPreview);
    setConversation(nextConversation);
    setActiveTurnId(nextConversation.activeTurn?.turnId ?? null);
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

  const sendMessageInternal = useCallback(async (text: string, ctx: WorkbenchSendContext = {}, autoContinue = false) => {
    const trimmed = text.trim();
    if (!trimmed) {
      return;
    }

    if (!autoContinue) {
      stopAutoContinueChain();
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
      const payload: SendMessagePayload = {
        text: trimmed,
        selectedReviewBlockId: ctx.selectedReviewBlockId,
        selectedPatchProposalId: ctx.selectedPatchProposalId,
        selectedMaterialIds: ctx.selectedMaterialIds,
        selectedOption: ctx.selectedOption,
      };
      const accepted = await sendWorkbenchMessage(payload);
      setActiveTurnId(accepted.turnId);
      setConversation((current) => ({
        ...current,
        entries: current.entries.map((entry) =>
          entry.id === localEntry.id ? { ...localEntry, turnId: accepted.turnId } : entry,
        ),
      }));
    } catch (error) {
      if (autoContinue) {
        stopAutoContinueChain();
      }
      await recoverAfterSendFailure(error, localEntry.id, setConversation, setActiveTurnId, setOperationError);
    } finally {
      setSending(false);
    }
  }, [stopAutoContinueChain]);

  const handleTerminal = useCallback(
    async (turn: TurnView) => {
      const nextPreview = await loadAll();
      await validateMappedProposals(nextPreview);
      await loadAll();
      setActiveTurnId(null);

      if (shouldAutoContinue(turn.result, autoContinueRoundsRef.current, autoContinueEnabledRef.current)) {
        const nextRound = autoContinueRoundsRef.current + 1;
        setAutoContinueRoundsValue(nextRound);
        setAutoContinueActive(true);
        await sendMessageInternal(AUTO_CONTINUE_MESSAGE, {}, true);
        return;
      }
      stopAutoContinueChain();
    },
    [loadAll, sendMessageInternal, setAutoContinueRoundsValue, stopAutoContinueChain, validateMappedProposals],
  );

  const polling = useTurnPolling(activeTurnId, handleTerminal);

  const loadOlder = useCallback(async () => {
    const before = conversation.entries[0]?.id;
    if (!before || !conversation.hasMore) {
      return;
    }
    const older = await fetchConversation({ before });
    setConversation((current) => ({
      entries: dedupeEntries([...older.entries, ...current.entries]),
      hasMore: older.hasMore,
      activeTurn: current.activeTurn,
    }));
  }, [conversation.entries, conversation.hasMore]);

  const sendMessage = useCallback(
    async (text: string, ctx: WorkbenchSendContext = {}) => {
      await sendMessageInternal(text, ctx, false);
    },
    [sendMessageInternal],
  );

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
        setActiveTurnId(accepted.turnId);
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
        setActiveTurnId(accepted.turnId);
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
    activeTurnId,
    sending,
    operationError,
    autoContinueEnabled,
    autoContinueActive,
    autoContinueRounds,
    polling,
    loadAll,
    loadOlder,
    sendMessage,
    setAutoContinueEnabled,
    pauseAutoContinue,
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

function readAutoContinuePreference(): boolean {
  if (typeof window === "undefined") {
    return true;
  }
  try {
    const stored = window.localStorage.getItem(AUTO_CONTINUE_STORAGE_KEY);
    return stored === null ? true : stored === "true";
  } catch {
    return true;
  }
}

function writeAutoContinuePreference(enabled: boolean): void {
  if (typeof window === "undefined") {
    return;
  }
  try {
    window.localStorage.setItem(AUTO_CONTINUE_STORAGE_KEY, enabled ? "true" : "false");
  } catch {
    // Browsers can deny storage; the in-memory switch still works for this page load.
  }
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
  setActiveTurnId: React.Dispatch<React.SetStateAction<string | null>>,
  setOperationError: React.Dispatch<React.SetStateAction<string>>,
) {
  const activeTurnId = await activeTurnIdFromError(error);
  if (activeTurnId) {
    setActiveTurnId(activeTurnId);
    setConversation((current) => ({
      ...current,
      entries: current.entries.map((entry) =>
        entry.id === localEntryId && entry.role === "author" ? { ...entry, turnId: activeTurnId } : entry,
      ),
    }));
    return;
  }

  try {
    const current = await fetchConversation();
    if (current.activeTurn) {
      setConversation(current);
      setActiveTurnId(current.activeTurn.turnId);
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

async function activeTurnIdFromError(error: unknown): Promise<string | null> {
  if (!(error instanceof ApiRequestError) || error.response.status !== 409) {
    return null;
  }
  try {
    const body = await error.response.clone().json();
    const detail = body?.detail;
    if (detail?.reason === "turn_in_progress" && typeof detail.activeTurnId === "string") {
      return detail.activeTurnId;
    }
  } catch {
    return null;
  }
  return null;
}
