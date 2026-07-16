BUILD_WORKBENCH_UNAVAILABLE = "创世织机暂时不可用，请稍后再试。"
BUILD_WORKBENCH_OPENED_GROUP = (
    "创世织机已打开。我已把作者专属链接发到你的私聊，请从私聊进入创作台继续。"
)
BUILD_WORKBENCH_OWNER_LINK_PREFIX = "这是你的创世织机作者链接："
BUILD_WORKBENCH_OWNER_LINK_SUFFIX = (
    "这条链接可以在其他设备打开同一个创作台，但只属于你这个创作台，不要转发给其他人。\n"
    "长时间没有操作会自动关闭；封包完成后会保留一段时间供你下载和查看成果。\n"
    "进入页面后，你可以先确认刚才的创作想法，再决定是否开始整理设定。"
)
BUILD_WORKBENCH_PRIVATE_DELIVERY_FAILED = (
    "我没能把创世织机链接发到你的私聊。请确认允许机器人私聊后，"
    "再在群里发送 /create world 或 /build world。"
)
BUILD_WORKBENCH_SEAL_NOTIFICATION_TEMPLATE = (
    "创世织机封包完成：{title}（{product_type}）。作者可在工作台下载。"
)
ACCOUNT_PROVISIONED_PRIVATE_TEMPLATE = (
    "黑门账号已开通。\n"
    "用户名：{qq_user_id}\n"
    "初始密码：{password}\n"
    "登录地址：{platform_url}\n"
    "首次登录后请立即修改密码。"
)
ACCOUNT_LOGIN_INFO_TEMPLATE = "用户名：{qq_user_id}\n登录地址：{platform_url}"
ACCOUNT_PASSWORD_RESET_TEMPLATE = "新密码：{password}\n首次使用新密码登录后请立即修改密码。"
ACCOUNT_NOT_PROVISIONED_GUIDANCE = "请先在已开通本服务的 QQ 群里发一句话以开通账号。"
ACCOUNT_BANNED_NOTICE = "账号已被封禁，请联系管理员。"
PREPARE_SEAL_NOTIFICATION_TEMPLATE = "《{title}》已准备完成。发送 /enter world 即可开团。"
BUILD_WORKBENCH_TOOL_STEP_LABELS = {
    "save_scenario_draft": "保存了剧本草稿",
    "validate_scenario_draft": "校验了剧本草稿",
    "save_background_package_draft": "保存了背景设定草稿",
    "validate_background_package_draft": "校验了背景设定草稿",
    "save_rule_package_draft": "保存了规则包草稿",
    "validate_rule_package_draft": "校验了规则包草稿",
    "save_draft_version": "保存了一版草稿",
    "read_draft_version": "查阅了历史草稿",
    "record_build_confirmation": "记录了确认凭据",
    "record_build_clearance": "记录了待办处理",
    "record_canon_fidelity_report": "完成了设定一致性检查",
    "record_playability_contract": "记录了玩法承诺",
    "record_play_unit_graph": "梳理了玩法结构",
    "record_generation_contract": "记录了随机内容约定",
    "record_build_semantic_gate_report": "完成了质量门检查",
    "record_rule_package_verification_report": "完成了规则包核验",
    "register_authoring_material": "登记了参考材料",
    "register_material_ref": "登记了材料引用",
    "read_material": "阅读了参考材料",
    "inspect_artifact": "检查了成果包",
    "list_artifact_candidates": "浏览了可用成果",
    "search_web": "查了一次资料",
    "update_workspace_summary": "整理了工作记忆",
    "update_workspace_index": "更新了工作索引",
    "record_workspace_note": "记了一条笔记",
    "read_conversation_events": "回顾了此前对话",
    "read_stage_reference": "查阅了创作参考",
    "list_patch_proposals": "查看了修改建议",
    "map_patch_proposal": "把修改意见转成了补丁",
    "seal_scenario_bundle": "封包了剧本",
    "seal_background_package": "封包了背景设定",
    "seal_rule_package": "封包了规则包",
}
BUILD_WORKBENCH_UNKNOWN_TOOL_STEP_LABEL = "执行了一步整理"
BUILD_WORKBENCH_TURN_FAILED_MESSAGE = "这次处理没有完成,请重新发送这句话。"
BUILD_WORKBENCH_TURN_INTERRUPTED_MESSAGE = "这次处理被打断了,请重新发送这句话。"
BUILD_WORKBENCH_CONTEXT_CAPACITY_MESSAGE = (
    "模型上下文容量不足,这次处理无法开始。这不是你这条消息的问题,重发也不会成功;"
    "请联系维护者检查模型上下文窗口配置(BUILD_MODEL_CONTEXT_WINDOW_TOKENS)。"
)
BUILD_WORKBENCH_SEALED_ENTRY_TEXT = "封包完成,成果已在下载区。"
BUILD_WORKBENCH_WITHHELD_PLACEHOLDER = (
    "这一轮我没能把结果整理成能给你看的话。请再发一句,我会接着做。"
)
NAPCAT_UNBOUND_PRIVATE_GUIDANCE = (
    "我还没有和你建立跑团上下文。请先在群里使用 /prepare world 参与准备，"
    "或在开团后使用 /enter world 进入跑团，再来私聊我。\n"
    "如需网页登录信息，请发送 /登录。"
)
RUN_WITHHELD_PUBLIC_NOTICE = "GM 正在整理这一段叙事，本轮暂不推进，请稍后再试或重新描述行动。"
TABLE_HALFWAY_REMINDER_TEMPLATE = "桌 {table_id} 的筹备时间已过一半，请尽快完成选卡并就绪。"
TABLE_FINAL_REMINDER_TEMPLATE = "桌 {table_id} 距离筹备截止只剩 24 小时，请尽快完成选卡并就绪。"
TABLE_DECISION_PRIVATE_TEMPLATE = (
    "桌 {table_id} 已到筹备时限且仍未全员就绪。请在桌控制台选择："
    "延长筹备、踢除未就绪者并开团，或取消桌。"
)
TABLE_DECISION_GROUP_TEMPLATE = (
    "桌 {table_id} 已到筹备时限，请发起者处理：延长、踢除未就绪者并开团，或取消。"
)
TABLE_HARD_CANCEL_TEMPLATE = "桌 {table_id} 在裁决期内无人处理，现已自动取消并归档。"
TABLE_OPENED_GROUP_TEMPLATE = "桌号：{table_id}\n剧本：{scenario_name}\n筹备时限：{deadline}"
TABLE_CONSOLE_LINK_TEMPLATE = "桌控制台：{url}"
TABLE_INVITE_DISCLOSURE = "私线内容将在结团后公开"
TABLE_INVITE_PRIVATE_TEMPLATE = (
    "你被邀请加入《{scenario_name}》（桌 {table_id}）。\n"
    "{disclosure}。\n筹备页面：{url}{credentials}"
)
TABLE_INVITE_CREDENTIALS_TEMPLATE = (
    "\n黑门账号已自动开通。\n用户名：{qq_user_id}\n初始密码：{password}\n首次登录后请立即修改密码。"
)
TABLE_INVITE_FALLBACK_TEMPLATE = (
    "@{qq_user_id} 暂时无法接收私聊邀请，请先私聊 bot 一句话以接收邀请。"
)
TABLE_INVITE_ACK_TEMPLATE = "已向 @{qq_user_id} 发出桌 {table_id} 的邀请。"
TABLE_STARTED_TEMPLATE = "桌 {table_id} 已正式开始，所有参与角色卡快照已保存。"
TABLE_CANCELLED_TEMPLATE = "桌 {table_id} 已取消并归档。"
CARD_ASSIST_DRAFT_SAVED = "角色卡草稿已保存。"
TABLE_ONLY_HOST_MESSAGE = "只有发起者可以执行这个桌操作。"
TABLE_NOT_FOUND_MESSAGE = "当前群里没有可操作的筹备桌。"
TABLE_ACTIVE_NOT_FOUND_MESSAGE = "当前群里没有可操作的进行中桌。"
TABLE_SUSPENDED_NOT_FOUND_MESSAGE = "当前群里没有可续的挂起桌。"
TABLE_INVITE_TARGET_REQUIRED = "请在 /邀请 后 @ 一位群成员。"
TABLE_OPEN_CODE_REQUIRED = "请使用 /开桌 <剧本码>。"
TABLE_REOPEN_ID_REQUIRED = "请使用 /重开 <桌号>。"
TABLE_GENERIC_FAILURE = "桌操作没有成功，请稍后重试。"
TABLE_ERROR_MESSAGES = {
    "account_not_active": "账号当前不可用，无法执行桌操作。",
    "account_not_found": "请先在白名单群里发一句话开通账号。",
    "departure_request_missing": "当前没有待确认的离场申请，或申请已经过期。",
    "departure_request_pending": "当前已有另一份待确认的离场申请。",
    "departure_selection_invalid": "离场选择无效，请使用“/选 N”或“/自定义 <内容>”。",
    "card_node_already_settled": "这张卡在本桌已经落过纪念节点。",
    "group_legacy_run_active": "本群还有进行中的旧版跑团，请先收尾旧团或换群。",
    "table_not_terminal": "这张桌还没有结团或取消，暂时不能重开。",
    "reopened_table_not_found": "没有找到可重开的桌。",
    "engine_validation_unavailable": "规则引擎暂时不可用，桌已退回就绪状态，请稍后重试开始。",
    "group_active_table_conflict": "本群已有进行中的桌，暂时不能开始或续起另一桌。",
    "group_not_whitelisted": "这个群未开通黑门服务。",
    "invalid_table_transition": "这张桌的当前状态不允许执行该操作，请刷新桌况后重试。",
    "invalid_qq_user_id": TABLE_INVITE_TARGET_REQUIRED,
    "no_openable_node": "这个系列暂时没有可开桌的正史节点。",
    "scenario_not_found": "没有找到这个剧本码,或你没有在本群开它的授权。",
    "scenario_not_openable": "没有找到这个剧本码,或你没有在本群开它的授权。",
    "scenario_unpublished": "这个剧本还没有可用版本。",
    "table_full": "这张桌已达到剧本人数上限。",
    "table_not_preparing": "这张桌已封闭邀请或不再筹备。",
    "table_not_active": TABLE_ACTIVE_NOT_FOUND_MESSAGE,
    "table_not_ready": "桌还未满足开始条件，请先查看 /桌况。",
    "table_not_suspended": TABLE_SUSPENDED_NOT_FOUND_MESSAGE,
    "table_not_settleable": "当前群里没有可结团的进行中或挂起桌。",
    "decision_pending": "这张桌已有待裁决事项，请先完成当前选择。",
    "settlement_decision_missing": "这张桌没有待确认的收尾选择，或选择已经过期。",
    "settlement_selection_invalid": "收尾选择无效，请重新选择。",
    "invalid_settlement_kind": "结团类型无效。",
    "table_settlement_missing": "结团记录不可用，请联系管理员。",
    "table_run_missing": "这张桌的运行记录不可用，请联系管理员。",
    "table_run_validation_failed": "剧本没有通过运行引擎校验，桌已退回就绪状态。",
}

TABLE_DEPARTURE_DEFAULT_OPTIONS = (
    ("在局势恶化前主动撤退", "departed"),
    ("向同伴告别后踏上另一段旅程", "departed"),
    ("在混乱中失踪，去向无人知晓", "departed"),
)
TABLE_DEPARTURE_NARRATIVE_FALLBACK = "角色向同伴作别，离开了这段仍在继续的旅程。"
TABLE_DEPARTURE_DIED_NARRATIVE_FALLBACK = "角色在最后的抉择中倒下，旅伴们带着这段记忆继续前行。"
TABLE_SUSPEND_NARRATIVE_FALLBACK = "这一幕暂告段落，众人在安全处歇脚，等待下一次相聚。"
TABLE_SUSPENSION_SUMMARY_FALLBACK = "桌在当前场景暂时挂起；原 run、卡快照与纪念树保持不变。"
TABLE_RESUME_NARRATIVE_FALLBACK = "前情仍在，众人重新回到未完的旅程中。"
TABLE_DEPARTURE_TARGET_REQUIRED = "请在 /离场 后 @ 一位当前参与者。"
TABLE_DEPARTURE_PLAYER_ACK = "离场申请已提交，发起者将选择离场方式。"
TABLE_BELOW_MINIMUM_CONTINUE_MESSAGE = (
    "当前人数低于剧本最低人数；本期按“继续跑（减员）”处理并已记录。"
)
TABLE_SETTLEMENT_ABORT_OPTION = "中止收档，不延续本桌的世界演进"
TABLE_SETTLEMENT_DEFAULT_OPTIONS = (
    ("撤离当前区域并向委托方上报未竟事项", "settled"),
    ("将未解事件暂时封存，约定故事在此悬置", "settled"),
    (TABLE_SETTLEMENT_ABORT_OPTION, "aborted"),
)
TABLE_SETTLEMENT_NARRATIVE_FALLBACK = "众人收起未竟的线索，为这段旅程写下暂时的句点。"
TABLE_SETTLEMENT_SUMMARY_FALLBACK = "这段旅程在当前节点告一段落，桌内记录与角色经历已归档。"
TABLE_SETTLEMENT_SEAT_SUMMARY_FALLBACK = "角色完成了本桌旅程，其经历已写入纪念树。"
TABLE_SETTLEMENT_ANNOUNCEMENT_TEMPLATE = (
    "桌 {table_id} 已结团，摘要、成就与揭幕内容现已对全桌成员开放。"
)
TABLE_REOPENED_TEMPLATE = "原桌 {source_table_id} 已重开为 {table_id}，原参与者邀请已重新发送。"
ACHIEVEMENT_SYSTEM_FIRST_TABLE_NAME = "初次归档"
ACHIEVEMENT_SYSTEM_FIRST_TABLE_CONDITION = "完成第一场被归档的桌。"
ACHIEVEMENT_SYSTEM_FIRST_TABLE_REASON = "这是玩家完成并归档的第一场桌。"
ACHIEVEMENT_SYSTEM_FIVE_TABLES_NAME = "旅途成章"
ACHIEVEMENT_SYSTEM_FIVE_TABLES_CONDITION = "完成五场被归档的桌。"
ACHIEVEMENT_SYSTEM_FIVE_TABLES_REASON = "这是玩家完成并归档的第五场桌。"
ACHIEVEMENT_SYSTEM_THREE_CARD_SURVIVALS_NAME = "故人长行"
ACHIEVEMENT_SYSTEM_THREE_CARD_SURVIVALS_CONDITION = "同一角色卡在三场正常结团中存续。"
ACHIEVEMENT_SYSTEM_THREE_CARD_SURVIVALS_REASON = "这张角色卡已在三场正常结团中存续。"
TABLE_ABORTED_ANNOUNCEMENT_TEMPLATE = (
    "桌 {table_id} 已中止收档，角色经历与揭幕内容现已对全桌成员开放。"
)


def build_workbench_owner_link_message(owner_url: str) -> str:
    return f"{BUILD_WORKBENCH_OWNER_LINK_PREFIX}{owner_url}\n{BUILD_WORKBENCH_OWNER_LINK_SUFFIX}"


def table_settlement_announcement(table_id: str, kind: str) -> str:
    template = (
        TABLE_ABORTED_ANNOUNCEMENT_TEMPLATE
        if kind == "aborted"
        else TABLE_SETTLEMENT_ANNOUNCEMENT_TEMPLATE
    )
    return template.format(table_id=table_id)


def table_settlement_options_message(*, table_id: str, options) -> str:
    lines = [f"桌 {table_id} 需要确认收尾方式："]
    for index, option in enumerate(options, start=1):
        suffix = "（中止收档）" if option.kind == "aborted" else ""
        lines.append(f"{index}. {option.text}{suffix}")
    lines.append("发起者可在群内发送“/选 1”（或对应编号），或“/自定义 <收尾方式>”。")
    return "\n".join(lines)


def table_reopened_group_message(source_table_id: str, table_id: str) -> str:
    return TABLE_REOPENED_TEMPLATE.format(
        source_table_id=source_table_id,
        table_id=table_id,
    )


def account_provisioned_private_message(
    qq_user_id: str,
    password: str,
    base_url: str,
) -> str:
    return ACCOUNT_PROVISIONED_PRIVATE_TEMPLATE.format(
        qq_user_id=qq_user_id,
        password=password,
        platform_url=f"{base_url.rstrip('/')}/platform",
    )


def account_login_info_message(qq_user_id: str, base_url: str) -> str:
    return ACCOUNT_LOGIN_INFO_TEMPLATE.format(
        qq_user_id=qq_user_id,
        platform_url=f"{base_url.rstrip('/')}/platform",
    )


def account_password_reset_message(password: str) -> str:
    return ACCOUNT_PASSWORD_RESET_TEMPLATE.format(password=password)


def build_workbench_seal_notification(title: str, product_type: str) -> str:
    return BUILD_WORKBENCH_SEAL_NOTIFICATION_TEMPLATE.format(
        title=title,
        product_type=product_type,
    )


def prepare_seal_notification(title: str) -> str:
    safe_title = title.strip() if isinstance(title, str) and title.strip() else "未命名准备包"
    return PREPARE_SEAL_NOTIFICATION_TEMPLATE.format(title=safe_title)


def build_workbench_tool_step_label(tool: str) -> str:
    return BUILD_WORKBENCH_TOOL_STEP_LABELS.get(
        tool,
        BUILD_WORKBENCH_UNKNOWN_TOOL_STEP_LABEL,
    )


def build_workbench_model_round_label(round_no: int) -> str:
    return f"第 {round_no} 轮思考"


def table_halfway_reminder(table_id: str) -> str:
    return TABLE_HALFWAY_REMINDER_TEMPLATE.format(table_id=table_id)


def table_final_reminder(table_id: str) -> str:
    return TABLE_FINAL_REMINDER_TEMPLATE.format(table_id=table_id)


def table_decision_private_message(table_id: str) -> str:
    return TABLE_DECISION_PRIVATE_TEMPLATE.format(table_id=table_id)


def table_decision_group_message(table_id: str) -> str:
    return TABLE_DECISION_GROUP_TEMPLATE.format(table_id=table_id)


def table_hard_cancel_message(table_id: str) -> str:
    return TABLE_HARD_CANCEL_TEMPLATE.format(table_id=table_id)


def table_opened_group_message(
    table_id: str,
    scenario_name: str,
    deadline: str,
) -> str:
    return TABLE_OPENED_GROUP_TEMPLATE.format(
        table_id=table_id,
        scenario_name=scenario_name,
        deadline=deadline,
    )


def table_console_link_message(url: str) -> str:
    return TABLE_CONSOLE_LINK_TEMPLATE.format(url=url)


def table_invite_private_message(
    *,
    table_id: str,
    scenario_name: str,
    url: str,
    qq_user_id: str,
    initial_password: str | None,
) -> str:
    credentials = ""
    if initial_password is not None:
        credentials = TABLE_INVITE_CREDENTIALS_TEMPLATE.format(
            qq_user_id=qq_user_id,
            password=initial_password,
        )
    return TABLE_INVITE_PRIVATE_TEMPLATE.format(
        table_id=table_id,
        scenario_name=scenario_name,
        disclosure=TABLE_INVITE_DISCLOSURE,
        url=url,
        credentials=credentials,
    )


def table_invite_fallback_message(qq_user_id: str) -> str:
    return TABLE_INVITE_FALLBACK_TEMPLATE.format(qq_user_id=qq_user_id)


def table_invite_ack_message(table_id: str, qq_user_id: str) -> str:
    return TABLE_INVITE_ACK_TEMPLATE.format(table_id=table_id, qq_user_id=qq_user_id)


def table_started_message(table_id: str) -> str:
    return TABLE_STARTED_TEMPLATE.format(table_id=table_id)


def table_cancelled_message(table_id: str) -> str:
    return TABLE_CANCELLED_TEMPLATE.format(table_id=table_id)


def table_departure_options_message(
    *,
    table_id: str,
    qq_user_id: str,
    options,
) -> str:
    lines = [f"桌 {table_id} 的 @{qq_user_id} 待确认离场方式："]
    for index, option in enumerate(options, start=1):
        suffix = "（阵亡）" if option.kind == "died" else ""
        lines.append(f"{index}. {option.text}{suffix}")
    lines.append("发起者可在群内发送“/选 1”（或对应编号），或“/自定义 <离场方式>”。")
    return "\n".join(lines)


def table_status_message(tables: list[dict]) -> str:
    if not tables:
        return TABLE_NOT_FOUND_MESSAGE
    lines = []
    invite_labels = {
        "accepted": "已接受",
        "declined": "已拒绝",
        "invited": "待回应",
        "removed": "已移除",
    }
    status_labels = {
        "active": "进行中",
        "cancelled": "已取消",
        "preparing": "筹备中",
        "ready": "就绪",
        "suspended": "挂起",
    }
    for table in tables:
        lines.append(
            f"桌 {table['id']}｜{table['scenarioName']}｜"
            f"{status_labels.get(table['status'], table['status'])}"
        )
        for seat in table["seats"]:
            readiness = "已就绪" if seat["ready"] else "未就绪"
            invite = invite_labels.get(seat["inviteStatus"], seat["inviteStatus"])
            lines.append(f"- {seat['qqUserId']}：{invite} / {readiness}")
    return "\n".join(lines)


def table_command_error_message(reason: str) -> str:
    return TABLE_ERROR_MESSAGES.get(reason, TABLE_GENERIC_FAILURE)
