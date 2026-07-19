export type ProductType = "scenario" | "background-package" | "rule-package" | (string & {});
export type ContentMode = "authored-scenario" | "authored-sandbox" | "freeform" | "toolkit-generator" | "hybrid";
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
  selected?: boolean;
  lastRead?: MaterialLastRead;
}

export interface MaterialLastRead {
  requestId?: string;
  status?: string;
  kind?: string;
  truncated?: boolean;
  artifactId?: string;
  member?: string;
}

export interface MaterialRef {
  id: string;
  kind?: string;
  title?: string;
  url?: string;
  fileName?: string;
  status?: string;
  retentionExpiresAt?: string;
  artifactId?: string;
}

export interface MaterialWarning {
  url: string;
  reason: string;
}

export interface DraftRef {
  id?: string | null;
  version?: number;
}

export interface DownloadableArtifact {
  artifactId: string;
  manifestSummary: Record<string, unknown>;
  sha256?: string;
  sizeBytes?: number;
  retentionExpiresAt?: string;
}

export type DocumentViewKind = "reading" | "structure" | (string & {});
export type DocumentNodeKind = string;
export type RendererKind =
  | "reading"
  | "graph"
  | "table"
  | "entity"
  | "markdown"
  | "schema"
  | "code"
  | "validation"
  | "generic"
  | (string & {});

export interface SourceAnchor {
  productType: ProductType;
  sourceKind: "draft-content" | "playability-record" | "artifact-member" | "derived-view";
  sourceKey: string;
  semanticId?: string;
  jsonPointer?: string;
  memberId?: string;
  textAnchor?: {
    exact: string;
    prefix?: string;
    suffix?: string;
  };
  lineAnchor?: {
    startLine: number;
    endLine: number;
    exact: string;
  };
  revision: {
    sourceRecordId?: string;
    draftVersion?: number;
    contentHash: string;
  };
}

export interface DocumentOutlineNode {
  id: string;
  parentId?: string;
  title: string;
  nodeKind: DocumentNodeKind;
  renderer: RendererKind;
  childCount: number;
  hasBody: boolean;
  reviewUnitId?: string;
  attentionCount: number;
}

export interface DocumentProductSummary {
  productType: ProductType;
  title: string;
  draftRef?: DraftRef;
  sealedArtifactId?: string;
  readOnly: boolean;
  supportedViews: DocumentViewKind[];
  outline: DocumentOutlineNode[];
}

export interface DocumentCatalog {
  products: DocumentProductSummary[];
  attentionCount: number;
  reviewCounts: Record<string, number>;
}

export interface DocumentNode {
  id: string;
  title: string;
  nodeKind: DocumentNodeKind;
  renderer: RendererKind;
  payload: unknown;
  anchor: SourceAnchor;
  referenceIds: string[];
  capabilities: {
    discuss: boolean;
    requestChange: boolean;
    directPatch: boolean;
    readOnlyReason?: string;
  };
  reviewUnitId?: string;
  etag: string;
}

export interface DocumentSearchResult {
  nodeId: string;
  title: string;
  nodeKind?: DocumentNodeKind;
  renderer?: RendererKind;
  [key: string]: unknown;
}

export interface DocumentSearchPage {
  results: DocumentSearchResult[];
  nextCursor: string | null;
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

export interface ReviewEvent {
  kind: "shown" | "accepted" | "rejected" | "applied-author-edit";
  contentHash: string;
  eventId: string;
  userId: string;
  createdAt: string;
  note?: string;
}

export interface ReviewUnit {
  id: string;
  productType: ProductType;
  title: string;
  purpose?: string;
  blockingLevel: "required" | "advisory";
  nodeId?: string;
  excerpt?: string;
  anchor: SourceAnchor;
  currentContentHash: string;
  effectiveStatus: "unshown" | "pending" | "confirmed" | "stale" | "rejected";
  history: ReviewEvent[];
}

export interface JsonPatchOperation {
  op: "add" | "remove" | "replace";
  path: string;
  value?: unknown;
}

export interface PatchProposal {
  id: string;
  productType: ProductType;
  sourceAnchor: SourceAnchor;
  baseJsonPointer?: string;
  baseContentHash: string;
  originalRenderedContent: unknown;
  authorEditedText?: string | null;
  reviewBlockId?: string;
  blockType?: string;
  baseDraftId?: string;
  baseDraftVersion?: number;
  baseDraftPath?: Array<string | number>;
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
  reviewUnitId?: string;
  title?: string;
  nodeId?: string;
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
  attentionCount: number;
  decisionAgendas: Partial<Record<ProductType, DecisionAgendaProjection>>;
  reviewCounts: Record<string, number>;
  materials: MaterialItem[];
  downloads: DownloadableArtifact[];
  readiness: Readiness;
}

export type WorkbenchPreviewPayload = Omit<WorkbenchPreview, "title" | "decisionAgendas" | "materials" | "downloads" | "readiness"> & {
  title?: string | null;
  decisionAgendas?: Partial<Record<ProductType, DecisionAgendaProjection>>;
  materials?: MaterialItem[];
  downloads?: DownloadableArtifact[];
  readiness?: Partial<Readiness> & {
    blockers?: ReadinessBlocker[];
    counts?: Record<string, number>;
    materials?: Record<string, number>;
  };
};

export interface AuthorOption { id: string; label: string; hint?: string }

export interface AttentionRef {
  id: string;
  sourceKind: "agenda" | "content-block" | "review-block";
  sourceId: string;
}

export interface CandidateSet {
  title: string;
  prompt?: string;
  selection: {
    mode: "single" | "multiple";
    minSelections: number;
    maxSelections: number;
    allowCustom: boolean;
  };
  options: Array<{
    id: string;
    label: string;
    summary: string;
    impact?: string;
  }>;
}

export interface AttentionItem {
  id: string;
  type: "candidate-set" | "question" | "confirmation" | "review";
  title: string;
  summary: string;
  action: "choose" | "answer" | "confirm" | "review";
  productType: ProductType;
  sourceKind: string;
  sourceKey: string;
  sourceHash: string;
  candidateSet?: CandidateSet;
  reviewUnitId?: string;
  excerpt?: string;
  nodeId?: string;
  blockingLevel?: "required" | "advisory";
  purpose?: string;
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
  | {
      id: string;
      role: "author";
      text: string;
      materialRefs?: MaterialRef[];
      materialWarnings?: MaterialWarning[];
      rootTurnId?: string;
      createdAt: string;
    }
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
