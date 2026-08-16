# Artifact Package v2

Artifact Package v2 是黑门内部的制品交换格式。代码中的 `artifact_packages` 模块、schema 和测试是最终真源；本文只记录稳定概念。

## 容器

- 格式版本为 `2.0`，支持的主版本为 `2`。
- `packageKind` 固定为 `artifact-package`。
- 包可以是目录或 ZIP；根元数据文件固定为 `package.json`。
- ZIP 内的成员路径必须是安全的相对路径，不能逃逸包根目录。

`package.json` 包含：

- `formatVersion`、`packageKind`。
- `manifest`：领域信息、阶段、主成员、来源、能力和依赖。
- `members`：成员元数据表。
- `readProfiles`：按任务划分的读取计划。
- `entityIndex`、`chunkRefs`、`provenance`。

## Manifest

稳定字段包括：

- `domainType`：`scenario`、`prepared-session`、`run-state`、`campaign`、`background-package`、`rule-package`、`review` 或 `other`。
- `schemaVersion`、`id`、`title`、`createdAt`。
- `stage.producedBy`：`build`、`prepare`、`run`、`import` 或 `system`。
- `stage.handoffTo`：`build`、`prepare`、`run`、`archive` 或 `none`。
- `primaryMemberId`：必须指向现有成员。
- `source`、`capabilities`、`dependencies`。

依赖包含角色、包 ID、可选版本、SHA-256，以及可选的成员前缀。规则引擎依赖必须实际携带对应成员，不能只声明外部路径。

## Member

每个成员具有稳定 ID、包内路径、角色、媒体类型、SHA-256、字节长度、摘要和 audience。读取时会重新计算哈希；负载缺失或哈希不一致必须拒绝。

Audience 可以是：

- `public`、`group`、`owner`、`gm`；
- `seat`，并必须带 `seatId`；
- `audit`、`service`；
- `reveal-on-settlement`。

可见性由调用者上下文与成员 audience 共同决定。成员存在不表示当前调用者可以读取。

## Read Profile

读取计划按 build、prepare、run 或 audit 等任务命名。每一项引用成员 ID 或成员模式，并声明：

- `inline: full`：完整放入上下文；
- `inline: summary`：只放摘要；
- `inline: none`：按需读取；
- 可选 `maxTokens`：正整数上限。

Profile 还可以声明 forbidden 引用。可见性过滤先于读取计划解析。

## 交接契约

代码保留三类主要契约：

- `scenario-to-prepare-v2`：build → prepare，需要 scenario、lobby、player setup 和有效 validation report。
- `prepared-session-to-run-v2`：prepare → run，需要公开 session、scenario、公开/GM run state 和有效 validation report。
- `camp-to-build-v2`：run → build，需要 campaign、provenance 和有效 validation report。

契约会校验格式版本、领域类型、生产/消费阶段、主成员角色、必要角色、能力引用、依赖自包含性、权限可见性和 validation report 状态。

## 安全限制

- 根元数据最大 1 MiB；单成员最大 32 MiB。
- 对较大 ZIP 条目限制压缩比，防止压缩炸弹。
- 成员 ID 必须唯一，路径必须留在包根，主成员和能力引用不能悬空。
- 哈希、schema 和 audience 校验失败时不得降级为宽松读取。
