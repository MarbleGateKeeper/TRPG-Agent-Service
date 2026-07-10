export type ProductType = "scenario" | "background-package" | "rule-package" | (string & {});
export type ReviewDecisionLabel = "accepted" | "edited" | "rejected" | "delegated" | "waived";

export type WorkbenchStatus = "active" | "sealed" | "expired" | "archived" | (string & {});
export type DraftStatus = "draft" | "review" | "blocked" | "ready" | "sealed" | (string & {});

export interface MaterialItem {
  id: string;
  kind?: string;
  stageSessionId?: string;
  ownerUserId?: string;
  groupId?: string;
  title: string;
  url?: string;
  fileName?: string;
  mediaType?: string;
  sizeBytes?: number;
  status: "uploaded" | "importing" | "validated" | "attached" | "rejected" | "expired" | (string & {});
  sha256?: string;
  sourceEventIds?: string[];
  validation?: Record<string, unknown>;
  artifactId?: string;
  createdAt?: string;
  retentionExpiresAt?: string;
}

export interface DraftRef {
  draftId?: string | null;
  draftType?: ProductType | null;
  version?: number;
}

export interface DownloadableArtifact {
  artifactId: string;
  manifestSummary: Record<string, unknown>;
  sha256?: string;
  sizeBytes?: number;
  retentionExpiresAt?: string;
}

export interface WorkbenchSession {
  stageSessionId: string;
  ownerUserId: string;
  groupId: string;
  status: WorkbenchStatus;
  artifactRetentionExpiresAt?: string;
  materialRetentionExpiresAt?: string;
  pendingLaunchIntent?: string | { text?: string; receivedAt?: string };
  sealedArtifactIds?: string[];
  sealedAt?: string;
  archivedAt?: string;
  expiredAt?: string;
  lastActivityAt?: string;
}

export interface WorkbenchProcessingSummary {
  accepted: boolean;
  workspaceChanged: boolean;
  changedPaths: string[];
  createdDraftId?: string;
  noopReason?: "no_workspace_change" | "tool_parse_failed" | "tool_failed" | string;
  authorMessage?: string;
  currentAction?: string;
  lastProgressAt?: string;
  recentCompleted?: TurnStep[];
  outcomeSummary?: string;
  validationChange?: ValidationChange;
}

export interface ValidationChange {
  passed: boolean;
  errorCount: number;
  warningCount: number;
  added: number;
  resolved: number;
  unchanged: number;
}

export interface WorldLayer {
  id: string;
  kind: string;
  materialId?: string;
  artifactId?: string;
  title: string;
  status: DraftStatus;
  sha256?: string;
  sourceRefs?: Record<string, unknown>;
}

export interface TreeNode {
  id: string;
  kind: string;
  productType: ProductType;
  title: string;
  draftRef: DraftRef;
  children?: string[];
  parentId?: string;
  section?: string;
  contentBlockId?: string;
}

export interface ContentBlock {
  id: string;
  productType: ProductType;
  section: string;
  title: string;
  content: unknown;
  draftRef: DraftRef;
  sourceEventIds: string[];
  validation?: Record<string, unknown>;
}

export interface ReviewDecision {
  decision?: string;
  label?: string;
  note?: string | null;
  eventId?: string | null;
  userId?: string | null;
  status?: string;
  decidedBy?: string;
  decidedAt?: string;
}

export interface ReviewBlock {
  id: string;
  productType: ProductType;
  blockType: string;
  required: boolean;
  status: string;
  draftId: string;
  draftVersion: number;
  draftPath: Array<string | number>;
  contentHash: string;
  title: string;
  shownEventIds: string[];
  decisionEventIds: string[];
  decisions: ReviewDecision[];
  shownDraftId?: string;
  shownDraftVersion?: number;
  shownContentHash?: string;
  shownMarkdown?: string;
  shownJson?: unknown;
}

export interface JsonPatchOperation {
  op: "add" | "remove" | "replace";
  path: string;
  value?: unknown;
}

export interface PatchProposal {
  id: string;
  reviewBlockId: string;
  productType: ProductType;
  blockType: string;
  baseDraftId: string;
  baseDraftVersion: number;
  baseDraftPath: Array<string | number>;
  baseContentHash: string;
  originalRenderedContent: unknown;
  originalMarkdown?: string | null;
  authorEditedMarkdown?: string | null;
  authorId?: string | null;
  status: string;
  structuredPatch?: JsonPatchOperation[];
  validation?: Record<string, unknown>;
  mappingError?: Record<string, unknown>;
  history: Array<Record<string, unknown>>;
}

export interface ReadinessBlocker {
  reason: string;
  id?: string;
  kind?: string;
  message?: string;
  severity?: "warning" | "blocker" | "info" | (string & {});
  reviewBlockId?: string;
  patchProposalId?: string;
  productType?: ProductType;
  blockType?: string;
  status?: string;
  materialId?: string;
  artifactId?: string;
  [key: string]: unknown;
}

export interface ReadinessWarning {
  reason: string;
  productType?: ProductType;
  kind?: string;
  status?: string;
  stage?: string;
  title?: string;
  [key: string]: unknown;
}

export type PlayabilityIssueScope =
  | string
  | {
      kind?: string;
      unitId?: string;
      productType?: string;
      [key: string]: unknown;
    };

export interface PlayabilityIssue {
  obligationId: string;
  scope: PlayabilityIssueScope;
  status: "pass" | "warning" | "fail" | "not-applicable" | (string & {});
  severity: "blocking" | "important" | "advisory" | (string & {});
  message: string;
  repairHint?: string;
  whyItMatters?: string;
  appliesBecause?: string;
  technicalEvidenceRefs?: string[];
}

export interface PlayabilityUnitSummary {
  unitId: string;
  title: string;
  unitKinds: string[];
  facets: string[];
  structuralRoles: string[];
  parentUnitId?: string | null;
  childUnitIds: string[];
  localRhythm?: Record<string, unknown>;
  pressureProfile?: Record<string, unknown>;
  informationProfile?: Record<string, unknown>;
  ruleProfile?: Record<string, unknown>;
  randomnessProfile?: Record<string, unknown>;
  visibilityProfile?: Record<string, unknown>;
}

export interface PlayabilityReadiness {
  playPromise?: {
    publicPitch?: string;
    gmPromise?: string;
    preparePromise?: string;
    runPromise?: string;
    pressureCeiling?: string;
    rulesWeightCeiling?: string;
    randomnessPolicy?: string;
    authorConfirmed?: boolean;
  };
  unitGraph?: {
    units: PlayabilityUnitSummary[];
    compositeCount: number;
  };
  qualityIssues?: {
    blocking: PlayabilityIssue[];
    important: PlayabilityIssue[];
    advisory: PlayabilityIssue[];
    notApplicable: PlayabilityIssue[];
  };
  randomness?: {
    summary?: string;
    generationMode?: string;
    prepareFinalization?: string;
    runTimeGeneration?: string;
    outputInvariants?: string[];
  } | null;
  prepareRunPreview?: {
    prepareVisible?: string;
    runVisible?: string;
    readFirstMembers?: string[];
    missingReadPlanMembers?: string[];
  };
}

export interface ResolvedDependency {
  package?: string;
  version?: string;
  artifactId?: string;
  productType?: ProductType;
  title?: string;
  name?: string;
  [key: string]: unknown;
}

export interface Readiness {
  ready: boolean;
  productType: ProductType;
  blockers: ReadinessBlocker[];
  warnings: ReadinessWarning[];
  counts: Record<string, number>;
  materials: Record<string, number>;
  playability?: PlayabilityReadiness;
  resolvedDependencies: ResolvedDependency[];
}

export interface WorkbenchVersion {
  draftId?: string | null;
  draftType?: ProductType | null;
  version?: number;
}

export interface WorkbenchLedgersPayload {
  reviewBlocks?: ReviewBlock[];
  patchProposals?: PatchProposal[];
  events?: Array<Record<string, unknown>>;
  confirmationLedger?: Record<string, unknown>;
  confirmationLedgers?: Record<string, unknown>;
  decisionAgendas?: Record<string, DecisionAgendaProjection>;
  [key: string]: unknown;
}

export interface WorkbenchLedgers extends WorkbenchLedgersPayload {
  reviewBlocks: ReviewBlock[];
  patchProposals: PatchProposal[];
  decisionAgendas?: Record<string, DecisionAgendaProjection>;
}

export type DecisionAgendaStatus =
  | "open"
  | "proposed"
  | "decided"
  | "deferred"
  | "not-applicable"
  | "upcoming"
  | (string & {});

export interface DecisionAgendaItem {
  kind: string;
  title: string;
  prompt?: string;
  status: DecisionAgendaStatus;
  source: "ledger" | "agenda" | (string & {});
  stage?: string;
  summary?: string;
  sourceEventIds?: string[];
}

export interface DecisionAgendaStage {
  stage: string;
  title: string;
  items: DecisionAgendaItem[];
}

export interface DecisionAgendaProjection {
  productType: ProductType;
  stages: DecisionAgendaStage[];
  progress: {
    decided: number;
    visible: number;
  };
}

export interface WorkbenchPreview {
  stageSessionId: string;
  stage: string;
  title: string;
  session: WorkbenchSession;
  activeProductTypes: ProductType[];
  worldLayers: WorldLayer[];
  structureTree: TreeNode[];
  contentBlocks: ContentBlock[];
  sourceMaterials: MaterialItem[];
  materials: MaterialItem[];
  downloads: DownloadableArtifact[];
  versions: WorkbenchVersion[];
  ledgers: WorkbenchLedgers;
  readiness: Readiness;
  attentionItems: AttentionItem[];
}

export type WorkbenchPreviewPayload = Omit<
  WorkbenchPreview,
  "title" | "sourceMaterials" | "materials" | "downloads" | "versions" | "ledgers" | "readiness"
> & {
  title?: string | null;
  sourceMaterials?: MaterialItem[];
  materials?: MaterialItem[];
  downloads?: DownloadableArtifact[];
  versions?: WorkbenchVersion[];
  ledgers?: WorkbenchLedgersPayload;
  readiness?: Partial<Readiness> & {
    blockers?: ReadinessBlocker[];
    counts?: Record<string, number>;
    materials?: Record<string, number>;
  };
};

export interface SelectedOption {
  sourceTurnId: string;
  optionId: string;
  label: string;
}

export interface AuthorOption { id: string; label: string; hint?: string }

export interface AttentionRef {
  id: string;
  sourceKind: "agenda" | "content-block" | "review-block";
  sourceId: string;
}

export interface AttentionOption {
  id: string;
  label: string;
  summary?: string;
  selectedOption: SelectedOption;
}

export interface AttentionItem {
  id: string;
  type: "choice" | "question" | "confirmation" | "review";
  title: string;
  summary: string;
  action: "choose" | "answer" | "confirm" | "review";
  sourceRef: AttentionRef;
  options?: AttentionOption[];
  productType: ProductType;
}

export interface TurnStep {
  id: string;
  kind: "model-call" | "tool";
  label: string;
  executionStatus: "running" | "completed" | "failed";
  outcome?: "passed" | "needs-work" | "blocked";
  detail?: string;
  at?: string;
}

export interface TaskResult {
  replies: string[];
  authorOptions: AuthorOption[];
  attentionRef?: AttentionRef;
  processing: WorkbenchProcessingSummary;
}

export type TaskStatus =
  | "running"
  | "waiting-author"
  | "completed"
  | "pausing"
  | "paused"
  | "stalled"
  | "failed"
  | "interrupted";

export interface TaskView {
  rootTurnId: string;
  status: TaskStatus;
  steps: TurnStep[];
  currentAction?: string;
  startedAt?: string;
  lastProgressAt?: string;
  heartbeatAt?: string;
  finishedAt?: string;
  recentCompleted: TurnStep[];
  outcomeSummary?: string;
  validationChange?: ValidationChange;
  result?: TaskResult;
  error?: { authorMessage: string };
}

export type ConversationEntry =
  | { id: string; role: "author"; text: string; rootTurnId?: string; createdAt: string }
  | { id: string; role: "assistant"; texts: string[]; authorOptions: AuthorOption[];
      workLog: TurnStep[]; processing?: WorkbenchProcessingSummary; attentionRef?: AttentionRef;
      rootTurnId?: string; createdAt: string }
  | { id: string; role: "system"; event?: string; text: string; createdAt: string }
  | { id: string; role: "error"; text: string; rootTurnId?: string; createdAt: string };

export interface ConversationPage {
  entries: ConversationEntry[];
  hasMore: boolean;
  activeTask: TaskView | null;
}
