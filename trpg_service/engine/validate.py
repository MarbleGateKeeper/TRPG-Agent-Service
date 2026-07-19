#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""engine/validate.py — 实例对 schema 的机械校验（准入校验的核心：把不合格的产出物拦在交给下游之前）。

设计依据见 docs/02-准备世界.md「G·综合+准入校验」与总纲接口章。
自由生成的 LLM 输出对"可执行状态"不可靠 => 产出物在交给下游前，先**机械校验**：
格式不对就拦下、报出具体哪条不合，由生成方修复后再放行准入。

按**复合扩展名**自动选契约：
  *.bgpkg.json   → background-package   *.scn.json     → scenario
  *.session.json → session(prepare 桌面层)  *.run.json   → run-state
  *.camp.json    → campaign             *.shard.json   → segment-shard(巨型战役分片)
  *.ruleengine.json → rule-engine(规则引擎包清单·包自带 Python 引擎+数据+rules.md·规则内容不由中央校验、走 verify_bundle.py)
其它(如 resolution / bundle-manifest 片段)用 --schema 显式指定。
  (world-model 是纯 $defs 定义库·被别的 schema $ref 复用·不直接校验实例。)

用法：
  python engine/validate.py path/to/foo.scn.json
  python engine/validate.py some.json --schema resolution
  python engine/validate.py a.run.json b.camp.json     # 可批量
  退出码 0=全部通过，1=有不合/出错。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

# Windows 控制台默认 GBK，强制 UTF-8 输出
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except Exception:
        pass

SCHEMAS_DIR = Path(__file__).resolve().parent.parent / "schemas"

# 复合扩展名 → schema 文件名(去 .schema.json)
EXT_MAP = {
    ".bgpkg.json": "background-package",
    ".scn.json": "scenario",
    ".session.json": "session",
    ".run.json": "run-state",
    ".camp.json": "campaign",
    ".shard.json": "segment-shard",
    ".ruleengine.json": "rule-engine",
}


def _load_registry():
    """把 schemas/ 下所有契约按各自 $id 注册进 referencing.Registry，
    使跨文件 $ref(如 'world-model.schema.json#/$defs/Entity')可解析。"""
    from referencing import Registry, Resource

    resources = []
    for path in SCHEMAS_DIR.glob("*.schema.json"):
        doc = json.loads(path.read_text(encoding="utf-8"))
        sid = doc.get("$id")
        if not sid:
            continue
        resources.append((sid, Resource.from_contents(doc)))
    return Registry().with_resources(resources)


def _schema_name_for(instance_path: Path, explicit: str | None) -> str | None:
    if explicit:
        return explicit
    name = instance_path.name
    for ext, schema in EXT_MAP.items():
        if name.endswith(ext):
            return schema
    return None


def validate_file(instance_path: Path, explicit_schema: str | None = None) -> list[str]:
    """校验单个实例。返回错误信息列表(空=通过)。"""
    from jsonschema import Draft202012Validator

    schema_name = _schema_name_for(instance_path, explicit_schema)
    if not schema_name:
        return [
            f"无法判断该用哪个 schema：{instance_path.name}。"
            f"用复合扩展名(*.scn.json 等)或 --schema 指定。"
        ]
    schema_path = SCHEMAS_DIR / f"{schema_name}.schema.json"
    if not schema_path.exists():
        return [f"找不到契约：{schema_path}"]

    try:
        instance = json.loads(instance_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        return [f"不是合法 JSON：{e}"]

    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    validator = Draft202012Validator(schema, registry=_load_registry())
    errors = sorted(validator.iter_errors(instance), key=lambda e: list(e.path))
    out = []
    for e in errors:
        loc = "/".join(str(p) for p in e.path) or "(根)"
        out.append(f"[{loc}] {e.message}")
    return out


_DENSE_KW = ["调查", "谜", "推理", "命题", "恐怖", "悬疑", "解谜", "mystery", "horror", "investigation", "theme"]
_RELAX_KW = ["游览", "观光", "生活", "治愈", "闲", "日常", "sandbox", "exploration", "sightseeing", "slice"]


def _density_diagnosis(instance: dict) -> list[str]:
    """P1 密度夯实(D4·sparsityDiagnosis)：逐据点用 siteContentMode + dominant 轴推薄处诊断。
    skeleton-stub 据点在『要密度』的 dominant 轴(调查/谜题/命题/恐怖)上 → 疑 under-authored(该写没写·警)；
    toolkit-generated → 合理 by-design(不警)；fully-authored → 正常。判据=对照同本 experienceProfile.axes 基线、
    不按单一阈值(守『别拿人类比例当天花板』)。密度是读数、只产 warn 不硬失败。"""
    warns: list[str] = []
    ep = instance.get("experienceProfile") or {}
    dom = [a for a in (ep.get("axes") or []) if a.get("role") == "dominant"]
    dom_txt = " ".join((str(a.get("axis", "")) + " " + str(a.get("value", ""))) for a in dom)
    demands_density = any(k in dom_txt for k in _DENSE_KW)
    relaxed = any(k in dom_txt for k in _RELAX_KW)
    for n in (instance.get("nodeGraph") or {}).get("nodes", []) or []:
        if n.get("siteContentMode") == "skeleton-stub" and demands_density and not relaxed:
            warns.append(
                f"[密度诊断] 据点 {n.get('id')} 标 skeleton-stub，但本剧本 dominant 轴偏『要密度』"
                f"（{dom_txt[:40]}）——疑 under-authored(该写没写、非有意留白)：补 authored，或确认它本该走 toolkit-generated。")
        # toolkit-generated=by-design / fully-authored=正常 / 轴偏松或无 dominant=可能 intentional-blank → 均不警
    return warns


def _competitive_gate(instance: dict) -> tuple[list[str], list[str]]:
    """P2·PVP 契约闸：`conflictOrientation`≠PvE 才触发(守『默认 PvE 不过度泛化』)——
    则 `competitive` 须定胜负条件(err)、宜有平衡(warn)；有 hiddenRoleDesign 则 castingOptions 应能私密分发隐藏目标(接座位地基)。"""
    errs: list[str] = []
    warns: list[str] = []
    co = (instance.get("meta") or {}).get("conflictOrientation", "PvE")
    if co == "PvE":
        return errs, warns  # 默认·不触发
    comp = instance.get("competitive") or {}
    if not comp.get("winConditions"):
        errs.append(f"[PVP] conflictOrientation={co} 但 competitive.winConditions 缺——PvP 本须定胜负条件(区别于世界结局 endingMatrix)。")
    if not comp.get("playerBalance"):
        warns.append(f"[PVP] conflictOrientation={co} 但无 competitive.playerBalance(玩家间平衡设计·作者自定)——确认对抗设计在场。")
    if comp.get("hiddenRoleDesign"):
        opts = ((instance.get("playerSetup") or {}).get("castingOptions")) or []
        if not any(o.get("secretObjective") for o in opts):
            warns.append("[PVP] 有 competitive.hiddenRoleDesign 但 castingOptions 无 secretObjective——隐藏目标须能私密分发到座位(接座位地基 L3)。")
    return errs, warns


def lint_scenario(instance: dict) -> tuple[list[str], list[str]]:
    """双柱重设计的额外闸——超出 schema 形状的内容检查(对 scenario / segment-shard 跑)。
    返回 (errors, warnings)：errors 致命、warnings 仅提示(读数/疑点)。"""
    errs: list[str] = []
    warns: list[str] = []
    content_mode = (instance.get("meta") or {}).get("contentMode")
    flexible_mode = content_mode in ("freeform", "toolkit-generator")

    lc = instance.get("localCanon") or {}
    sea = instance.get("sea") or {}
    sea_ents = sea.get("entities") or []
    all_ents = (lc.get("entities") or []) + sea_ents

    def facts_of(e: dict) -> list:
        return (e.get("coreFacts") or []) + (e.get("textureFacts") or [])

    # 1) 海不进强制注入：recruitable=false 的事实不得 salience=always（矛盾·致命）
    for e in all_ents:
        for fct in facts_of(e):
            if fct.get("recruitable") is False and fct.get("salience") == "always":
                errs.append(
                    f"[海·矛盾] 实体 {e.get('id')} 有一条 recruitable=false(不可被剧情征用)的事实"
                    f"却用了 salience=always(每拍强制注入)——海不该进强制注入，二者矛盾。")

    # 2) "海被写成剧情"扫描：本该是非剧情的海实体/闲笔，被偷偷写成承载剧情的线（只警告、不致命）
    leak_kw = ["承载", "杠杆", "为第", "伏笔", "反转", "命题", "收割", "代言", "象征"]

    def text_of(e: dict) -> str:
        parts = [e.get("summary", "") or ""]
        for fct in facts_of(e):
            parts.append(fct.get("value", "") or fct.get("content", "") or "")
        return " ".join(p for p in parts if p)

    for e in sea_ents:
        hit = [k for k in leak_kw if k in text_of(e)]
        if hit:
            warns.append(f"[海被写成剧情] 海实体 {e.get('id')} 文本含承载剧情的词 {hit}——海可能被偷偷写成剧情线，复查。")
    for tx in (sea.get("texture") or []):
        c = tx.get("content", "") or ""
        hit = [k for k in leak_kw if k in c]
        if hit:
            warns.append(f"[海被写成剧情] 海·闲笔『{c[:24]}…』含承载剧情的词 {hit}——闲笔不该点题/承载剧情。")

    # 3) 承重密度读数（提示·非失败）
    total = sum(len(facts_of(e)) for e in all_ents)
    bearing = sum(1 for e in all_ents for fct in facts_of(e) if fct.get("recruitable") is not False)
    if total:
        warns.append(
            f"[密度读数] 承重事实占比 ≈ {bearing/total:.0%}（{bearing}/{total}）。"
            f"接近 100% = 可能密不透风、缺海(这是读数、不是硬失败)。"
            f"理想占比随 experienceProfile 多维配比变、且同一本可分部位混合密度"
            f"(游览/可住性轴重→海应占大头、调查/命题轴重→适中)——"
            f"对照本剧本 experienceProfile.anchor/axes 判断，别按单一阈值。")
    warns += _density_diagnosis(instance)  # P1·sparsityDiagnosis 逐据点诊断
    if not flexible_mode:
        _ce, _cw = _competitive_gate(instance)  # P2·PVP 契约闸(默认 PvE 不触发)
        errs += _ce
        warns += _cw

    # 4) 连锁哑火比例（提示）
    rs = [r for tick in (instance.get("defaultTimeline") or []) for r in (tick.get("rippleStatus") or [])]
    if rs:
        fizz = sum(1 for r in rs if r.get("status") == "fizzled")
        if fizz / len(rs) < 0.4:
            warns.append(
                f"[哑火配额] 连锁哑火 {fizz}/{len(rs)} < 40%——可能每条涟漪都精确命中下一拍"
                f"(密不透风的指纹)，检查。")

    # ── prepare 重定位后:内容现住 build,闸跟过来(治审计『无机器闸』) ──────────
    # 5) 三线索冗余:每个 conclusionKey 须 ≥3 条线索指向(Alexandrian·防单点卡死)
    clue_by_key: dict = {}
    for n in (instance.get("nodeGraph") or {}).get("nodes", []) or []:
        for c in (n.get("clues") or []):
            ck = c.get("conclusionKey")
            if ck:
                clue_by_key.setdefault(ck, 0)
                clue_by_key[ck] += 1
    for ck, cnt in clue_by_key.items():
        if cnt < 3 and not flexible_mode:
            errs.append(f"[三线索] 结论 {ck!r} 只有 {cnt} 条线索指向(<3)——单点卡死风险(三线索律)。")

    # 6) 玩家面菜单齐全(Requirement A:否则 prepare 没数据、剧本不考虑人数与建卡)
    ps = instance.get("playerSetup")
    casting_ids: set = set()
    ap_ids = {a.get("id") for a in (instance.get("accessPoints") or [])}
    ss_ids = {s.get("id") for s in (instance.get("strongStart") or [])}
    if flexible_mode:
        brief = (ps or {}).get("briefSpoilerFree")
        if not isinstance(brief, str) or not brief.strip():
            errs.append(
                f"[玩家面] contentMode={content_mode} 要求 "
                "playerSetup.briefSpoilerFree 非空白。"
            )
    if ps is None:
        if not flexible_mode:
            warns.append("[玩家面] 无 playerSetup——prepare 将无菜单可选(若非纯片段/测试件，补全人数/选角/建卡标准)。")
    else:
        pszn = ps.get("partySize") or {}
        if not flexible_mode and not (pszn.get("supportsSolo") or pszn.get("supportsMulti")):
            errs.append("[玩家面] playerSetup.partySize 未对单人/多人表态(supportsSolo/supportsMulti 至少一为真)。")
        opts = ps.get("castingOptions") or []
        if not flexible_mode and not opts:
            errs.append("[玩家面] playerSetup.castingOptions 为空——至少给一个选角选项。")
        for o in opts:
            casting_ids.add(o.get("id"))
            if not flexible_mode and o.get("kind") in ("self-build", "archetype"):
                hr = ((o.get("characterCreation") or {}).get("hardRequirements")) or []
                if not hr:
                    errs.append(f"[玩家面] 自建/原型选项 {o.get('id')!r} 缺硬性要求(hardRequirements)——自建必须有硬性约束(Requirement A)。")
            # per-option 引用解析(Requirement B)
            for er in (o.get("entryRefs") or []):
                if er not in ap_ids:
                    message = f"[玩家面·引用] 选角 {o.get('id')!r} 的 entryRef {er!r} 不在 accessPoints。"
                    (warns if flexible_mode else errs).append(message)
            sr = o.get("strongStartRef")
            if sr and sr not in ss_ids:
                message = f"[玩家面·引用] 选角 {o.get('id')!r} 的 strongStartRef {sr!r} 不在 strongStart。"
                (warns if flexible_mode else errs).append(message)
        # 多人支持⇒选角/聚光灯够分(提示)
        if not flexible_mode and (ps.get("partySize") or {}).get("supportsMulti"):
            spotlit = {s.get("spotlightFor") for s in (instance.get("sideThreads") or []) if s.get("spotlightFor")}
            mx = (ps.get("partySize") or {}).get("max")
            if mx and mx > 1 and len(opts) < 2 and not spotlit:
                warns.append(f"[多人] 支持多人(max={mx})但选角选项<2 且无 sideThread.spotlightFor——确认多人聚光灯够分。")

    # 7) appliesToCasting 反向引用解析(Requirement B)
    for a in (instance.get("accessPoints") or []):
        for cid in (a.get("appliesToCasting") or []):
            if cid not in casting_ids:
                message = f"[玩家面·引用] accessPoint {a.get('id')!r} 的 appliesToCasting {cid!r} 不在 castingOptions。"
                (warns if flexible_mode else errs).append(message)
    for s in (instance.get("strongStart") or []):
        for cid in (s.get("appliesToCasting") or []):
            if cid not in casting_ids:
                message = f"[玩家面·引用] strongStart {s.get('id')!r} 的 appliesToCasting {cid!r} 不在 castingOptions。"
                (warns if flexible_mode else errs).append(message)

    # 8) 两轨数值自洽:没挂规则集应有 statSchema(提示)
    if not (instance.get("meta") or {}).get("rulePackages") and not instance.get("statSchema"):
        warns.append("[数值] 自由叙事轨(未挂规则集)却无 statSchema——建卡/判定将无数值体系可依(补 statSchema 或挂规则集)。")

    return errs, warns


def _find_scenario_for(session_path: Path, scenario_id: str) -> dict | None:
    """给 session 找同目录/run/ 下匹配 scenarioId 的 *.scn.json，载入返回(供 lint_session 解析引用)。"""
    for d in [session_path.parent, Path("run"), SCHEMAS_DIR.parent / "run"]:
        if not d.is_dir():
            continue
        for p in d.glob("*.scn.json"):
            try:
                doc = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                continue
            if (doc.get("meta") or {}).get("scenarioId") == scenario_id:
                return doc
    return None


def lint_session(instance: dict, session_path: Path) -> tuple[list[str], list[str]]:
    """大厅准入闸(prepare 产物·终于机器化·治审计『大厅无机器闸』)：
    选难度/选角/可选规则的引用须解析到 scenario 菜单；人数落区间；规则集轨 stats 合法范围。
    需要同目录/run 下的 scenario 解析引用;找不到则只做能自洽的检查、其余降为提示。返回 (errors, warnings)。"""
    errs: list[str] = []
    warns: list[str] = []
    scn = _find_scenario_for(session_path, (instance.get("meta") or {}).get("scenarioId", ""))
    if scn is None:
        warns.append("[大厅] 找不到对应 *.scn.json，跳过菜单引用解析(只校验了 session 自身形状)。")
        return errs, warns

    presets = {d.get("id") for d in (scn.get("difficultyPresets") or [])}
    ps = scn.get("playerSetup") or {}
    casting = {o.get("id"): o for o in (ps.get("castingOptions") or [])}
    optrules = {o.get("id") for o in (ps.get("optionalRules") or [])}
    pcs = instance.get("playerCharacters") or []

    # 难度选档解析
    sd = instance.get("selectedDifficulty")
    if presets and sd not in presets:
        errs.append(f"[大厅] selectedDifficulty {sd!r} 不在 scenario.difficultyPresets {sorted(presets)}。")
    # 选角解析
    for sc in (instance.get("selectedCasting") or []):
        if sc.get("castingOptionRef") not in casting:
            errs.append(f"[大厅] selectedCasting 引用 {sc.get('castingOptionRef')!r} 不在 scenario.playerSetup.castingOptions。")
    # 可选规则解析
    for r in (instance.get("selectedOptionalRules") or []):
        if r not in optrules:
            errs.append(f"[大厅] selectedOptionalRules {r!r} 不在 scenario.playerSetup.optionalRules(菜单外的＝该回 build)。")
    # 人数落区间
    psz = ps.get("partySize") or {}
    n = len(pcs)
    lo, hi = psz.get("min"), psz.get("max")
    if lo and n < lo:
        errs.append(f"[大厅] 玩家角色 {n} 个 < partySize.min {lo}。")
    if hi and n > hi:
        errs.append(f"[大厅] 玩家角色 {n} 个 > partySize.max {hi}。")
    if n == 1 and psz and not psz.get("supportsSolo"):
        warns.append("[大厅] 单人开局但 scenario 标 supportsSolo=false。")
    # (规则集轨 stats 合法范围校验已下放：规则引擎随包走·由包的引擎/rules.md 定合法范围·中央不再跨制品校验)
    # 硬性要求结构在场(纯散文要求交对抗子代理·此处只查自建选项有没有忽略硬性要求字段)
    for sc in (instance.get("selectedCasting") or []):
        opt = casting.get(sc.get("castingOptionRef"))
        if opt and opt.get("kind") in ("self-build", "archetype"):
            hr = ((opt.get("characterCreation") or {}).get("hardRequirements")) or []
            if hr:
                warns.append(f"[大厅] 角色 {sc.get('pcId')} 走自建选项 {opt.get('id')!r}，请确认满足其硬性要求({len(hr)} 条·散文项交对抗核查)。")

    # 座位表完整性(多人/PVP 地基·L0 身份)：seats 可选；座位=椅子(座位↔人映射归场务·不在此校验)。
    # present 则有 pcId 的座位 seat↔pc 须 1:1；空椅子(大厅期未选角)合法。
    seats = instance.get("seats") or []
    if seats:
        pc_ids = {pc.get("id") for pc in pcs}
        seen_pc: dict = {}
        for s in seats:
            sid, pid = s.get("seatId"), s.get("pcId")
            if pid is None:
                continue                                  # 空椅子·合法·跳过 pc 关联校验
            if pid not in pc_ids:
                errs.append(f"[座位] seat {sid!r} 的 pcId {pid!r} 不在 playerCharacters。")
            if pid in seen_pc:
                errs.append(f"[座位] pcId {pid!r} 被两个座位共享({seen_pc[pid]!r} 与 {sid!r})——seat↔pc 须 1:1。")
            seen_pc[pid] = sid
        uncovered = pc_ids - set(seen_pc)
        if uncovered:
            errs.append(f"[座位] 有座位表但角色 {sorted(uncovered)} 没分到座位(多人身份须每角色一座位)。")
        seat_ids = {s.get("seatId") for s in seats}
        for pp in ((instance.get("safety") or {}).get("perPlayer") or []):
            ref = pp.get("seat")
            if ref and ref not in seat_ids:
                warns.append(f"[座位] safety.perPlayer.seat {ref!r} 不在 seats(无座位表时可填 displayName)。")
        # PVP 隐藏目标分发兜底(治 prepare 漏把 castingOption.secretObjective 分发进座位·与 build 侧机器闸对称)
        if (scn.get("meta") or {}).get("conflictOrientation", "PvE") != "PvE":
            pc_to_opt = {sc.get("pcId"): casting.get(sc.get("castingOptionRef"))
                         for sc in (instance.get("selectedCasting") or [])}
            for s in seats:
                opt = pc_to_opt.get(s.get("pcId"))
                if opt and opt.get("secretObjective") and not s.get("secretObjective"):
                    warns.append(f"[座位·PVP] 座位 {s.get('seatId')!r}(角色 {s.get('pcId')}) 的选角带隐藏目标，但 seats[].secretObjective 为空——prepare 漏分发？隐藏目标须私密分发到座位(L3)。")
    return errs, warns


def lint_runstate(instance: dict) -> tuple[list[str], list[str]]:
    """运行存档闸(多人/PVP 地基·L2 视角)：overlay 私密事实的 audience(per-座位可见性)
    须解析到真角色(party[].id)。防『audience 标了不存在的 pcId → 私密事实没人看见/错人看见』。"""
    errs: list[str] = []
    warns: list[str] = []
    party_ids = {p.get("id") for p in (instance.get("party") or [])}
    if not party_ids:
        return errs, warns  # 没 party 无从校验(早期/最小存档)
    overlay = ((instance.get("worldState") or {}).get("overlay")) or {}
    for bucket in ("entities", "events", "narratives", "relations"):
        for item in (overlay.get(bucket) or []):
            bad = [a for a in (item.get("audience") or []) if a not in party_ids]
            if bad:
                errs.append(f"[可见性] overlay.{bucket} 的 {item.get('id')!r} audience {bad} 不在 party(私密事实指向不存在的角色)。")
    return errs, warns


def main() -> None:
    ap = argparse.ArgumentParser(description="实例对 schema 的准入校验")
    ap.add_argument("files", nargs="+", help="要校验的实例文件(可多个)")
    ap.add_argument("--schema", default=None,
                    help="显式指定契约名(如 resolution / scenario / session)")
    args = ap.parse_args()

    try:
        import jsonschema  # noqa: F401
        import referencing  # noqa: F401
    except ModuleNotFoundError:
        print("缺少依赖：pip install jsonschema", file=sys.stderr)
        sys.exit(2)

    any_fail = False
    for f in args.files:
        p = Path(f)
        if not p.exists():
            print(f"✗ {f}：文件不存在")
            any_fail = True
            continue
        errs = validate_file(p, args.schema)
        # 双柱额外闸：对 scenario / segment-shard 跑内容 lint
        warns: list[str] = []
        schema_name = _schema_name_for(p, args.schema)
        if schema_name in ("scenario", "segment-shard") and not [e for e in errs if "不是合法 JSON" in e]:
            try:
                inst = json.loads(p.read_text(encoding="utf-8"))
                lint_errs, warns = lint_scenario(inst)
                errs = errs + lint_errs
            except Exception:
                pass
        if schema_name == "session" and not [e for e in errs if "不是合法 JSON" in e]:
            try:
                inst = json.loads(p.read_text(encoding="utf-8"))
                lint_errs, warns = lint_session(inst, p)
                errs = errs + lint_errs
            except Exception:
                pass
        if schema_name == "run-state" and not [e for e in errs if "不是合法 JSON" in e]:
            try:
                inst = json.loads(p.read_text(encoding="utf-8"))
                lint_errs, warns = lint_runstate(inst)
                errs = errs + lint_errs
            except Exception:
                pass
        if errs:
            any_fail = True
            print(f"✗ {f} —— 不合 {len(errs)} 处：")
            for e in errs:
                print(f"    {e}")
        else:
            print(f"✓ {f}")
        for w in warns:
            print(f"    ⚠ {w}")
    sys.exit(1 if any_fail else 0)


if __name__ == "__main__":
    main()
