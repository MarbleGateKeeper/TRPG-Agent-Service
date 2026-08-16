# Context

## Glossary

### Artifact

服务持久化记录，指向剧本、运行状态、导入内容、审阅结果或其他制品。

### Artifact Package

以 `package.json` 为根的 v2 交换格式，包含成员清单、内容摘要、哈希、权限、读取计划、来源与依赖。

### Package Kind

制品包的技术格式。v2 的固定值为 `artifact-package`。

### Domain Type

制品包表达的业务含义，例如 `scenario`、`run-state`、`campaign` 或 `rule-package`。

### Member

包内可独立寻址、校验和授权读取的内容单元。

### AI Read Plan

面向 build、prepare、run 或 audit 任务的成员读取计划，区分完整内联、摘要内联和按需读取。

### Visibility Audience

成员的授权范围，包括 public、group、owner、gm、seat、audit、service 和 reveal-on-settlement。

### Scenario

可发布并用于开桌的剧本作品；桌面固定使用某个不可变版本。

### Prepared Session

旧准备链产生的兼容性制品类型；当前平台桌面不以它作为用户导航概念。

### Run State

一次跑团的持久化工作状态，包括公开状态、GM 状态、日志、私密记录和审计信息。

### Rule Package

声明规则接口、文档、数据及可执行或可解释逻辑的制品包。

### Background Package

可复用的世界观、地点、组织、正典或其他背景内容。

### Content Extension

剧本版本或运行对额外规则、背景、安全或桌面内容的显式引用。

### Seat

桌面中的稳定参与位置，关联账户、角色卡、准备状态和座位级私密信息。

### Private Log

只允许对应座位及特权角色读取的独立日志。

### Audit Trace

用于诊断和复核规则、数值、状态变更及上下文裁剪的受限记录。

### Handoff Contract

对制品包的领域类型、生产阶段、消费阶段、必要成员角色和能力引用进行校验的契约。

### Legacy Terms

旧代码和兼容性数据中可能出现 `bundle`、`scenario-bundle`、`prepared-bundle`、`run-json`、`bundleManifest`、`bundleStatus`、`kind`、`session` 和 `scenarioId`。理解这些名称时应区分 legacy import、legacy compatibility、Package Kind、Domain Type、Prepared Session、Run State、Stage Session、scenario ID 与 package ID；新代码不应重新扩大这些旧含义。
