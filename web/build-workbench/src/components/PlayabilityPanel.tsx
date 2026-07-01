import {
  AlertTriangle,
  CheckCircle2,
  Circle,
  Dice5,
  FileText,
  GitBranch,
  Info,
  ListChecks,
  ShieldAlert,
} from "lucide-react";
import type { PlayabilityIssue, PlayabilityIssueScope, PlayabilityReadiness } from "../types";

interface PlayabilityPanelProps {
  playability?: PlayabilityReadiness;
}

const issueGroupLabels = {
  blocking: "必须处理",
  important: "重要提醒",
  advisory: "建议优化",
  notApplicable: "本次不适用",
} as const;

const issueGroupIcons = {
  blocking: ShieldAlert,
  important: AlertTriangle,
  advisory: Info,
  notApplicable: CheckCircle2,
} as const;

const scopeKindLabels: Record<string, string> = {
  document: "整份作品",
  draft: "草稿",
  unit: "段落",
  playUnit: "剧本段落",
  product: "作品",
  generation: "随机生成",
};

function hasPlayability(readiness?: PlayabilityReadiness): readiness is PlayabilityReadiness {
  if (!readiness) {
    return false;
  }
  const issueCount = Object.values(readiness.qualityIssues ?? {}).reduce((total, issues) => total + issues.length, 0);
  return Boolean(
    readiness.playPromise ||
      readiness.unitGraph ||
      readiness.randomness ||
      readiness.prepareRunPreview ||
      issueCount > 0,
  );
}

function valueOrEmpty(value?: string | null): string {
  return value?.trim() || "还没有记录";
}

function scopeKey(scope: PlayabilityIssueScope): string {
  if (typeof scope === "string") {
    return scope || "scope";
  }
  const parts = [
    typeof scope.kind === "string" ? scope.kind : undefined,
    typeof scope.unitId === "string" ? scope.unitId : undefined,
    typeof scope.productType === "string" ? scope.productType : undefined,
  ].filter(Boolean);
  return parts.join(":") || JSON.stringify(scope);
}

function scopeLabel(scope: PlayabilityIssueScope): string {
  if (typeof scope === "string") {
    return scope.trim() || "范围未记录";
  }
  const kind = typeof scope.kind === "string" ? scope.kind : undefined;
  const unitId = typeof scope.unitId === "string" ? scope.unitId : undefined;
  const productType = typeof scope.productType === "string" ? scope.productType : undefined;
  const label = kind ? (scopeKindLabels[kind] ?? kind) : "范围";
  return [label, unitId, productType].filter(Boolean).join(" - ");
}

function joinLabels(values?: string[]): string {
  return values?.filter(Boolean).join("、") || "未记录";
}

function profileValue(profile: Record<string, unknown> | undefined, keys: string[]): string {
  if (!profile) {
    return "未记录";
  }
  for (const key of keys) {
    const value = profile[key];
    if (typeof value === "string" && value.trim()) {
      return value.trim();
    }
    if (typeof value === "boolean") {
      return value ? "是" : "否";
    }
  }
  return "已记录";
}

function issueKey(issue: PlayabilityIssue, group: string, index: number): string {
  return [group, issue.obligationId, scopeKey(issue.scope), issue.status, index].join("|");
}

function IssueGroup({
  group,
  issues,
}: {
  group: keyof typeof issueGroupLabels;
  issues?: PlayabilityIssue[];
}) {
  const Icon = issueGroupIcons[group];
  const issueList = issues ?? [];

  return (
    <section className={`playability-issue-group issue-${group}`}>
      <div className="playability-section-title">
        <Icon size={15} />
        <h4>{issueGroupLabels[group]}</h4>
        <span>{issueList.length}</span>
      </div>
      {issueList.length === 0 ? (
        <p className="playability-empty-line">没有这一类问题。</p>
      ) : (
        <div className="playability-issue-list">
          {issueList.map((issue, index) => (
            <article className="playability-issue" key={issueKey(issue, group, index)}>
              <div>
                <strong>{issue.message || "玩法质量问题"}</strong>
                <small>{scopeLabel(issue.scope)}</small>
              </div>
              {issue.repairHint && <p>{issue.repairHint}</p>}
              {issue.whyItMatters && <p>{issue.whyItMatters}</p>}
            </article>
          ))}
        </div>
      )}
    </section>
  );
}

export default function PlayabilityPanel({ playability }: PlayabilityPanelProps) {
  if (!hasPlayability(playability)) {
    return (
      <section className="playability-panel empty-state" aria-label="玩法可读性">
        <FileText size={18} />
        <div>
          <strong>还没有玩法整理记录</strong>
          <p>当玩法承诺、剧本段落和质量检查完成后，会在这里显示给作者确认。</p>
        </div>
      </section>
    );
  }

  const playPromise = playability.playPromise;
  const units = playability.unitGraph?.units ?? [];
  const randomness = playability.randomness;
  const preview = playability.prepareRunPreview;

  return (
    <div className="playability-panel" aria-label="玩法可读性">
      <section className="playability-section">
        <div className="playability-section-title">
          <ListChecks size={16} />
          <h3>玩法承诺</h3>
        </div>
        <p className="playability-pitch">{valueOrEmpty(playPromise?.publicPitch)}</p>
        <div className="playability-facts">
          <div>
            <span>主持承诺</span>
            <strong>{valueOrEmpty(playPromise?.gmPromise)}</strong>
          </div>
          <div>
            <span>主持准备</span>
            <strong>{valueOrEmpty(playPromise?.preparePromise)}</strong>
          </div>
          <div>
            <span>跑团现场</span>
            <strong>{valueOrEmpty(playPromise?.runPromise)}</strong>
          </div>
          <div>
            <span>压力上限</span>
            <strong>{valueOrEmpty(playPromise?.pressureCeiling)}</strong>
          </div>
          <div>
            <span>规则重量</span>
            <strong>{valueOrEmpty(playPromise?.rulesWeightCeiling)}</strong>
          </div>
          <div>
            <span>随机策略</span>
            <strong>{valueOrEmpty(playPromise?.randomnessPolicy)}</strong>
          </div>
          <div>
            <span>作者确认</span>
            <strong>{playPromise?.authorConfirmed ? "已确认" : "待确认"}</strong>
          </div>
        </div>
      </section>

      <section className="playability-section">
        <div className="playability-section-title">
          <GitBranch size={16} />
          <h3>剧本段落</h3>
          <span>{units.length}</span>
        </div>
        {units.length === 0 ? (
          <p className="playability-empty-line">还没有整理剧本段落。</p>
        ) : (
          <div className="play-unit-list">
            {units.map((unit) => (
              <article className="play-unit-row" key={unit.unitId}>
                <Circle size={8} />
                <div>
                  <strong>{unit.title || unit.unitId}</strong>
                  <p>
                    {joinLabels(unit.unitKinds)} - {joinLabels(unit.facets)}
                  </p>
                  <small>
                    {joinLabels(unit.structuralRoles)}
                    {unit.childUnitIds.length ? ` - 子段落 ${unit.childUnitIds.length} 个` : ""}
                  </small>
                  <small>
                    规则 {profileValue(unit.ruleProfile, ["rulesWeight", "weight"])} - 随机{" "}
                    {profileValue(unit.randomnessProfile, ["policy", "mode"])} - 可见{" "}
                    {profileValue(unit.visibilityProfile, ["defaultAudience"])}
                  </small>
                </div>
              </article>
            ))}
          </div>
        )}
      </section>

      <section className="playability-section">
        <div className="playability-section-title">
          <ShieldAlert size={16} />
          <h3>质量问题</h3>
        </div>
        <div className="playability-issues">
          <IssueGroup group="blocking" issues={playability.qualityIssues?.blocking} />
          <IssueGroup group="important" issues={playability.qualityIssues?.important} />
          <IssueGroup group="advisory" issues={playability.qualityIssues?.advisory} />
          <IssueGroup group="notApplicable" issues={playability.qualityIssues?.notApplicable} />
        </div>
      </section>

      {(randomness || preview) && (
        <section className="playability-section">
          <div className="playability-section-title">
            <Dice5 size={16} />
            <h3>随机和生成</h3>
          </div>
          {randomness && (
            <div className="playability-facts">
              <div>
                <span>摘要</span>
                <strong>{valueOrEmpty(randomness.summary)}</strong>
              </div>
              <div>
                <span>生成模式</span>
                <strong>{valueOrEmpty(randomness.generationMode)}</strong>
              </div>
              <div>
                <span>准备阶段</span>
                <strong>{valueOrEmpty(randomness.prepareFinalization)}</strong>
              </div>
              <div>
                <span>运行阶段</span>
                <strong>{valueOrEmpty(randomness.runTimeGeneration)}</strong>
              </div>
              <div>
                <span>输出约束</span>
                <strong>{joinLabels(randomness.outputInvariants)}</strong>
              </div>
            </div>
          )}
          {preview && (
            <div className="playability-facts">
              <div>
                <span>准备可见</span>
                <strong>{valueOrEmpty(preview.prepareVisible)}</strong>
              </div>
              <div>
                <span>运行可见</span>
                <strong>{valueOrEmpty(preview.runVisible)}</strong>
              </div>
              <div>
                <span>优先读取</span>
                <strong>{joinLabels(preview.readFirstMembers)}</strong>
              </div>
              <div>
                <span>缺失读取</span>
                <strong>{joinLabels(preview.missingReadPlanMembers)}</strong>
              </div>
            </div>
          )}
        </section>
      )}
    </div>
  );
}
