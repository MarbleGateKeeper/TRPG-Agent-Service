import { JOURNEY_MILESTONES } from "./components/doc/journeyModel.ts";
import type { ProductType, Readiness } from "./types";

const versionSpectrumAriaLabel = "固定版本谱";
const scenarioVersionLabel = (version: number) => `剧本 v${version}`;
const packageVersionLabel = (name: string, version: number | null, majorUpgrade: boolean) =>
  `${name} v${version ?? "?"}${majorUpgrade ? " · 大版本" : ""}`;
const cardNodeKindLabels: Record<string, string> = {
  created: "初始卡",
  settled: "结团节点",
  aborted: "中止节点",
  departed: "离桌节点",
  died: "角色死亡节点",
  "major-fork": "大版本分支",
};
const nodeMetadataLabel = (kind: string, isLeaf: boolean) =>
  `${cardNodeKindLabels[kind] ?? "卡片节点"} · ${isLeaf ? "叶节点" : "分支节点"}`;

export const workbenchCopy = {
  interactions: {
    confirmTitle: (action: string) => `请确认${action ? `“${action}”` : "这项操作"}`,
    confirmBody: "此操作会立即生效，并且可能无法撤销。请确认是否继续。",
    confirmAction: "确认操作",
    cancelAction: "返回",
    actionSucceeded: (action: string) => `${action}已完成。`,
    actionFailed: (action: string) => `${action}没有成功，请查看页面提示后重试。`,
    toastRegion: "操作通知",
    toastClose: "关闭通知",
    detailEmptyObject: "空对象",
    detailEmptyArray: "空列表",
    detailNull: "无值",
    detailTrue: "是",
    detailFalse: "否",
    detailCycleGuard: "此处引用了上层内容，已停止重复展开。",
    detailDepthGuard: "内容嵌套过深，已停止继续展开。",
  },
  appTitle: "手稿工坊",
  appSubtitle: "持久化世界创作台",
  homeTitle: "手稿工坊",
  homeBody: "登录黑门平台后,在作品库里与 AI 共创剧本、背景设定或规则包。",
  home: {
    title: "手稿工坊",
    publicNavigation: "公开导航",
    commandExamplesLabel: "机器人指令示例",
    hero:
      "登录黑门平台后,从作品库打开创作工作台,与 AI 共创剧本、背景设定或规则包。作者在这里对话、确认、修改和封包,发布后的版本再用于开桌。",
    entryTitle: "从平台进入",
    flowTitle: "创作流程",
    playerGuideTitle: "玩家怎么玩",
    custodyTitle: "托管说明",
    commandExamples: ["/登录", "/开桌", "/开始", "/结团"],
    botSteps: [
      {
        title: "登录平台",
        text: "白名单群成员会自动获得账号。私聊机器人发送 /登录,再用 QQ 号和私发密码进入黑门平台。",
      },
      {
        title: "打开创作工作台",
        text: "从作品库为目标作品打开手稿工坊。上传参考材料,把创作想法写给 AI,并在工作台里处理确认项。",
      },
      {
        title: "发布并开桌",
        text: "封包完成后下载成果并发布版本,再由主持人在 QQ 群开桌和邀请玩家。Artifact Package v2 可用于平台导入导出和长期自管。",
      },
    ],
    flowSteps: [
      {
        title: "对话起稿",
        text: "把世界基调、剧本开场、规则想法或参考材料交给 AI,左侧对话会记录每一步工作。",
      },
      {
        title: "确认与修改",
        text: "在右侧查看手稿,对章节发起讨论或改写。重要内容必须确认后才能进入最终封包。",
      },
      {
        title: "封包下载",
        text: "阻塞项处理完成后生成成果包。请及时下载并自行长期保管。",
      },
    ],
    playerGuideSteps: [
      {
        title: "登录",
        text: "白名单群里首次互动会自动开通账号。私聊机器人发送 /登录,进入平台接受邀请、管理角色卡和查看记录。",
      },
      {
        title: "开桌与邀请",
        text: "主持人在群里发送 /开桌 选择已发布剧本版本,再用 /邀请 邀请玩家。玩家登录平台接受邀请并建立角色卡。",
      },
      {
        title: "就绪与开始",
        text: "所有席位完成角色卡并标记就绪后,主持人发送 /开始。系统固定入桌快照,随后公屏行动与私聊角色信息分别进入 run 引擎。",
      },
      {
        title: "结团与记录",
        text: "桌务可在群里 @bot 说明。主持人发送 /结团 并确认结局后,公开回放、席位私线、揭幕、卡纪念与成就按权限进入记录馆。",
      },
      {
        title: "安全",
        text: "任何人都可以随时喊 X-card 停下,先照顾玩家安全,再决定怎么继续。",
      },
    ],
    custody:
      "上传材料和封包成果只在当前创作期内托管。重要 Artifact Package v2 文件请作者导出后自行长期保存,不要共享账号凭据或工作台访问权。",
  },
  platform: {
    eyebrow: "黑门持久化世界",
    loading: "正在确认登录状态...",
    loginTitle: "登录黑门",
    loginBody: "使用机器人私发给你的 QQ 号与初始密码登录。",
    usernameLabel: "QQ 号",
    passwordLabel: "密码",
    loginAction: "登录",
    loginBusy: "正在登录...",
    loginFailed: "登录失败。请检查 QQ 号与密码；如需重置，请私聊机器人发送 /重置密码。",
    loginBanned: "该账号已被封禁，请联系管理员。",
    loginUnavailable: "登录服务暂时不可用，请稍后再试。",
    accountTitle: (qqUserId: string) => `账号 ${qqUserId}`,
    adminBadge: "管理员",
    creatorEnabled: "创作能力已开启",
    creatorDisabled: "创作能力已关闭",
    mustChangePasswordNotice: "你正在使用初始或重置密码，请立即设置自己的新密码。",
    changePasswordTitle: "修改密码",
    currentPasswordLabel: "当前密码",
    newPasswordLabel: "新密码（至少 10 位）",
    changePasswordAction: "保存新密码",
    changePasswordBusy: "正在保存...",
    changePasswordSuccess: "密码已更新。",
    changePasswordFailed: "密码没有更新。请检查当前密码，并确保新密码至少 10 位。",
    logout: "退出登录",
    logoutFailed: "退出登录没有成功，请稍后再试。",
    nav: {
      label: "平台导航",
      account: "账号",
      works: "作品库",
      series: "系列详情",
      tables: "我的桌",
      cards: "我的卡库",
      records: "记录馆",
    },
    records: {
      loading: "正在读取记录馆...",
      loadingPage: "正在读取下一页...",
      loadFailed: "记录馆暂时无法读取，请稍后重试。",
      notFound: "这份记录不存在，或你没有读取权限。",
      actionFailed: "操作没有成功，请稍后重试。",
      noSummary: "尚无摘要。",
      noExperience: "尚无经历摘要。",
      seriesHome: "系列记录馆",
      encyclopedia: "设定百科",
      noEncyclopedia: "当前没有可阅读的百科节点。",
      timeline: "正史时间线",
      noTimeline: "当前没有可阅读的正史节点。",
      tableArchive: "桌记录",
      noTables: "当前没有可阅读的桌记录。",
      hallOfFame: "名人堂",
      noHallOfFame: "当前还没有纪念节点。",
      openSourceTable: "查看来源桌记录",
      openTableRecord: "打开桌记录",
      publishLevel: (level: string) => ({
        private: "私有",
        targeted: "定向授权",
        public: "公开",
      })[level] ?? level,
      adoptedEvolution: (channel: string) =>
        channel === "world" ? "由世界演进提案采纳" : "由叠加内容提案采纳",
      tableStatus: (status: string) => ({
        preparing: "筹备中",
        ready: "已就绪",
        active: "进行中",
        suspended: "已挂起",
        settled: "已结团",
        aborted: "已中止收档",
        cancelled: "已取消",
      })[status] ?? status,
      cardNodeKind: (kind: string) => ({
        created: "初始卡",
        settled: "结团纪念",
        aborted: "中止纪念",
        departed: "离桌纪念",
        died: "角色阵亡",
        "major-fork": "大版本分支",
      })[kind] ?? "卡片节点",
      recordedAt: (value: string) => `开桌于 ${new Date(value).toLocaleString("zh-CN")}`,
      achievementCount: (count: number) => `获得 ${count} 项成就`,
      tableRecord: "桌记录",
      tableMeta: (participants: number, version: number) =>
        `${participants} 位参与者 · 剧本版本 ${version}`,
      settlementSummary: "结团摘要",
      seatSlices: "查看各席位经历切片",
      activeMetadataOnly: "桌仍在进行中；当前只展示允许读取的运行记录元信息与正文引用。",
      replay: "公屏回放",
      revealedArchive: "结团揭幕",
      revealAfterSettlement: "私线与揭幕条目将在结团后按服务端权限开放。",
      noRevealedResources: "本桌没有可读取的私线或揭幕条目。",
      noResources: "当前没有可读取的回放正文。",
      resourceLabel: (kind: string, seatId: string | null) => {
        if (kind === "public") return "公屏记录";
        if (kind === "private") return seatId ? `席位私线 ${seatId}` : "席位私线";
        return "结团揭幕条目";
      },
      emptyResource: "这一页没有正文。",
      resourceFailed: "这页正文没有读取成功。",
      loadNextPage: "继续读取",
      resourceComplete: "已读到正文末尾",
      cardSnapshots: "入桌卡快照",
      snapshotTakenAt: (value: string) => `快照时间 ${new Date(value).toLocaleString("zh-CN")}`,
      noSnapshots: "当前没有可读取的入桌快照。",
      achievements: "桌上成就",
      noAchievements: "当前没有已授予且有效的成就。",
      reopenTable: "从这桌重开",
      personalRecord: "个人记录馆",
      myChronicle: "我的纪念册",
      personalRecordBody: "查看角色卡纪念树、经历章节、参与过的桌与已获得成就。",
      changePassword: "修改密码",
      cardMemorialTrees: "卡纪念树",
      experienceTitle: "经历章节",
      retired: "已退役",
      noCards: "当前还没有角色卡。",
      myTables: "我的桌",
      unknownScenario: "未知剧本",
      myAchievements: "我的成就",
      awardSource: (source: string) => ({
        ai: "桌上叙事判定",
        milestone: "系统里程碑",
        host: "主持人授予",
      })[source] ?? source,
      authorRecords: "作者记录视角",
      authorRecordsBody: "进行中桌只显示元信息；终态桌展示结团记录与作者审计轨迹。",
      proposalQueue: "打开演进提案队列",
      scenarioTables: "剧本下的桌",
      tableIdentifier: (tableId: string) => `桌 ${tableId}`,
      authorTableMeta: (participants: number, value: string) =>
        `${participants} 位参与者 · ${new Date(value).toLocaleString("zh-CN")}`,
      resourceCount: (count: number) => `${count} 个正文引用`,
      auditTrace: "作者审计轨迹",
      noAudit: "没有可展示的审计记录。",
      activeAuthorMetadataOnly: "桌仍在进行中；作者视角不会展示正文、卡面或审计内容。",
      npcSearch: "NPC 借卡检索",
      npcSearchBody: "只读引用本系列玩家卡与终态经历章节；卡归属与演进权仍归原玩家。",
      npcQuery: "搜索卡名或经历",
      searchAction: "搜索",
      searching: "正在搜索...",
      readOnly: "只读引用",
      cardOwner: (accountId: string) => `归属账号 ${accountId}`,
      noNpcCards: "本系列没有匹配的玩家卡。",
    },
    works: {
      title: "作品库",
      body: "管理系列、剧本与内容包，并从既有作品继续创作新版本。",
      loading: "正在读取作品库...",
      loadFailed: "作品库暂时无法读取，请稍后重试。",
      actionFailed: "操作没有成功，请检查输入后重试。",
      importTooLarge: "包文件超过 25MB 上限，无法导入。",
      importInvalid: "这个文件不是可导入的 Artifact Package v2 包。",
      seriesTitle: "我的系列",
      scenariosTitle: "我的剧本",
      packagesTitle: "我的内容包",
      noSeries: "还没有系列。",
      noScenarios: "还没有剧本。",
      noPackages: "还没有内容包。",
      noSummary: "尚未填写简介。",
      publishLevel: "发布级别",
      privateLevel: "私有",
      targetedLevel: "定向授权",
      publicLevel: "公开库",
      versionsTitle: "版本",
      noVersions: "还没有已发布版本。",
      versionLabel: (version: number) => `版本 ${version}`,
      versionPlayerRange: (minPlayers: number | null, maxPlayers: number | null) =>
        `人数 ${minPlayers ?? "?"}–${maxPlayers ?? "?"}`,
      noMigrationNotes: "未填写迁移说明",
      versionSpectrumTitle: "固定版本谱",
      versionSpectrumAriaLabel,
      scenarioVersionLabel,
      packageVersionLabel,
      downloadVersion: "导出",
      completeReleaseInformation: "完善发布信息",
      publishNew: "发布新版",
      openWorkbench: "打开创作会话",
      seriesDetails: "系列详情",
      grantsTitle: "授权名单",
      noGrants: "当前没有定向授权。",
      grantType: "授权类型",
      accountGrant: "QQ 账号",
      groupGrant: "QQ群",
      grantId: "账号或群号",
      grantAction: "添加授权",
      revokeAction: "撤销",
      grantLabel: (type: "account" | "group", value: string) =>
        `${type === "account" ? "账号" : "群"} ${value}`,
      importTitle: "导入 Artifact Package v2",
      importHint: "导入后会保留原件，并把正文解析为可编辑的内容条目。单个包上限 25MB。",
      chooseFile: "选择包文件",
      importAction: "导入",
      importing: "正在导入...",
      importSuccess: "导入完成。",
      createTitle: "创建作品",
      createBody: "先建立系列，再把剧本或内容包归入对应系列。内容包也可以独立创建。",
      createType: "作品类型",
      createSeries: "系列",
      createScenario: "剧本",
      createRulePackage: "规则包",
      createBackgroundPackage: "背景包",
      createName: "名称",
      createSummary: "简介",
      createSeriesLink: "归属系列",
      createNoSeries: "不挂系列",
      createSelectSeries: "选择系列",
      createOverlay: "作为叠加背景包",
      createAction: "创建",
      creating: "正在创建...",
      createSuccess: (name: string) => `“${name}”已创建。`,
      nameRequired: "请填写作品名称。",
      seriesRequired: "剧本必须归入一个系列。",
      invalidOverlay: "只有背景包可以设为叠加包。",
      seriesUnavailable: "所选系列不存在或当前账号无权使用。",
      packageKind: (kind: "rule" | "background", overlay: boolean) =>
        kind === "rule" ? "规则包" : overlay ? "叠加背景包" : "基础背景包",
      shareCode: "开桌码",
      proposalsTitle: "结团演进提案",
      proposalsBody: "审核桌上发生的变化，并决定是否写入叠加内容或系列正史。",
      noProposals: "当前没有演进提案。",
      proposalChannel: (channel: "overlay" | "world") =>
        channel === "world" ? "世界演进" : "叠加内容",
      proposalSource: (tableId: string) => `来源桌 ${tableId}`,
      proposalStatus: (status: string) =>
        ({
          pending: "待审核",
          adopted: "已采纳",
          downgraded: "已降级为叠加内容",
          archived: "已留档",
        })[status] ?? status,
      adoptProposal: "采纳",
      downgradeProposal: "降级为叠加",
      archiveProposal: "留档",
      proposalAlreadyDecided: "这条提案已由另一操作完成裁决，请查看最新状态。",
    },
    releaseConfirmation: {
      title: "发布确认",
      loading: "正在读取发布版本...",
      loadFailed: "发布版本暂时无法读取，请稍后重试。",
      notFound: "没有找到这个作品版本，或它不属于当前账号。",
      backToWorks: "返回作品库",
      versionSummary: (version: number, versionId: string) => `版本 ${version} · ${versionId}`,
      stacksTitle: "固定内容栈",
      ruleStack: "规则栈",
      backgroundStack: "背景栈",
      migrationNotes: "迁移说明",
      migrationNotesHint: "说明已有角色卡或旧内容升级到本版本时需要注意的变化。",
      minPlayers: "最少玩家数",
      maxPlayers: "最多玩家数",
      majorUpgrade: "标记为大版本升级",
      majorUpgradeHint: "适用于需要显式迁移或重新适配的变化。",
      preservePrevious: "保留上一版本适配",
      preservePreviousHint: "允许仍兼容上一版本的内容继续使用。",
      locked: "该版本已被桌固定，发布参数不能再修改。",
      invalidPlayerRange: "玩家人数必须是正整数，且最少人数不能大于最多人数。",
      saveAction: "保存发布信息",
      saving: "正在保存...",
      saveSuccess: "发布信息已保存。",
      saveFailed: "发布信息没有保存，请稍后重试。",
    },
    tables: {
      title: "我的桌",
      body: "查看邀请、完成筹备，并管理你发起的桌。",
      loading: "正在读取桌信息...",
      loadFailed: "桌信息暂时无法读取。",
      actionFailed: "操作没有成功，请检查输入后重试。",
      invitationsTitle: "我的邀请",
      hostedTitle: "我发起的桌",
      openTableTitle: "发起新桌",
      openGroupLabel: "目标群",
      openScenarioLabel: "剧本",
      openScenarioOption: (name: string, version: number) => `${name} · 最新版本 ${version}`,
      openTableAction: "发起开桌",
      noOpenGroups: "没有可用于开桌的已验证群。",
      noOpenScenarios: "这个群当前没有可开的剧本。",
      noInvitations: "当前没有桌邀请。",
      noHosted: "当前没有你发起的桌。",
      tableStatusLabel: (status: string) =>
        ({
          preparing: "筹备中",
          ready: "已就绪",
          active: "进行中",
          suspended: "已挂起",
          settled: "已结团",
          aborted: "已中止收档",
          cancelled: "已取消",
        })[status] ?? status,
      inviteStatusLabel: (inviteStatus: string) =>
        ({
          invited: "待接受",
          accepted: "已接受",
          declined: "已拒绝",
          removed: "已移除",
        })[inviteStatus] ?? inviteStatus,
      tableListLabel: (name: string, statusLabel: string) => `${name} · ${statusLabel}`,
      tableLabel: (tableId: string) => `桌号 ${tableId}`,
      preparationEyebrow: "玩家筹备",
      lobbyTitle: "剧本前厅",
      lobbyUnavailable: "作者未提供前厅内容。",
      lobbyEntryLabel: (document: string, key: string) => `${document} · ${key}`,
      castingTitle: "选择角色",
      castingBody: "从剧本提供的角色入口开始，或继续使用现有建卡流程。",
      castingKindLabel: (kind: string) =>
        ({
          pregen: "预设角色",
          archetype: "角色原型",
          "self-build": "自行创建",
        })[kind] ?? kind,
      castingRequirements: "创建要求",
      pregenCardLabel: (name: string) => `预设卡面 · ${name}`,
      choosePregen: "选择此预设",
      prefillArchetype: "载入原型",
      chooseSelfBuild: "自行创建",
      confirmPregenTitle: "确认选择预设角色",
      confirmPregenBody: (label: string) => `将为你创建一张独立的“${label}”角色卡并直接上座。`,
      confirmPregenAction: "创建并上座",
      preparationProgressTitle: "筹备进度",
      preparationDeadlineTitle: "筹备截止",
      preparationCountdownLabel: (days: number, hours: number, minutes: number) =>
        `剩余 ${days} 天 ${hours} 小时 ${minutes} 分钟`,
      preparationExpired: "筹备时间已到",
      preparationDeadlineUnavailable: "截止时间不可用",
      playerRangeTitle: "人数要求",
      playerRangeLabel: (minimum: number | null, maximum: number | null) => {
        if (minimum !== null && maximum !== null) return `${minimum} 至 ${maximum} 人`;
        if (minimum !== null) return `至少 ${minimum} 人`;
        if (maximum !== null) return `最多 ${maximum} 人`;
        return "人数不限";
      },
      acceptedPlayerCount: (count: number) => `已接受 ${count} 人`,
      readinessCount: (ready: number, total: number) => `${ready} / ${total}`,
      readinessProgressLabel: "全桌就绪进度",
      invitationPending: "是否接受这次邀请？",
      accept: "接受邀请",
      decline: "拒绝邀请",
      reopenInviteNotice: "这是一张重开桌：接受邀请前，请先选择角色卡来源。",
      reopenAcceptSnapshot: "使用原桌快照接受",
      reopenAcceptCurrent: "使用当前卡节点接受",
      reopenNodeLabel: "当前卡节点",
      reopenChooseNode: "请选择一个卡节点",
      createCard: "新建极简卡",
      cardName: "角色名称",
      cardSheet: "JSON 卡面",
      createCardAction: "创建并选用",
      assignCard: "选用已有卡",
      existingCard: "兼容角色卡",
      assignCardAction: "选用这张卡",
      ready: "标记就绪",
      withdrawReady: "撤回就绪",
      invalidJson: "卡面必须是合法的 JSON 对象。",
      declinedNotice: "你已拒绝这次邀请。想反悔可以重新接受。",
      crossPackageTarget: "这个目标版本属于另一个规则包。跨规则包请使用复刻改造，而不是适配。",
      consoleEyebrow: "发起者控制台",
      consoleTitle: "桌控制台",
      readinessTitle: "就绪面板",
      unknownPlayer: "未知玩家",
      seatState: (inviteStatusLabel: string, ready: boolean) =>
        `${inviteStatusLabel} · ${ready ? "已就绪" : "未就绪"}`,
      inviteTitle: "邀请玩家",
      inviteQq: "QQ 号",
      inviteAction: "发送邀请",
      configTitle: "桌配置",
      deadline: "筹备截止时间",
      hostPlays: "发起者亲自参团",
      saveConfig: "保存配置",
      decisionTitle: "到期裁决",
      extendAction: "延长筹备",
      startWithoutUnready: "踢除未就绪并开始",
      cancelAction: "取消桌",
      startTitle: "开始桌",
      startAction: "开始",
      intermissionTitle: "运行控制",
      suspendAction: "挂起桌",
      resumeAction: "续起桌",
      suspensionSummaryTitle: "挂起摘要",
      noSuspensionSummary: "尚未保存挂起摘要。",
      departureTitle: "离场管理",
      departureAction: "发起离场",
      departurePending: "待确认的离场方式",
      departureDiedOption: "阵亡",
      departureChoose: (index: number) => `选择 ${index}`,
      departureCustomLabel: "自定义离场方式",
      departureCustomAction: "确认自定义离场",
      departureOutcome: (kind: string, narrative: string | null) =>
        `${kind === "died" ? "已阵亡" : "已离场"}${narrative ? ` · ${narrative}` : ""}`,
      settlementTitle: "结团",
      settlementBody: "发起收尾检查；没有自然终局时，需要先选择收尾方式。",
      requestSettlement: "发起结团",
      settlementPending: "待确认的收尾方式",
      cardGrowthPreviewTitle: "本次结团的卡面变化提案（待主持人确认）",
      settlementChoose: (index: number) => `选择 ${index}`,
      settlementAbortedOption: "中止收档",
      settlementCustomLabel: "自定义收尾方式",
      settlementCustomAction: "确认自定义收尾",
      settlementSummaryTitle: "结团摘要",
      settlementKind: (kind: "settled" | "aborted") =>
        kind === "aborted" ? "中止收档" : "正常结团",
      revealSummaryTitle: "揭幕条目",
      noRevealEntries: "本桌没有额外揭幕条目。",
      noRevealSummary: "条目摘要不可用",
      achievementsTitle: "本桌成就",
      noAchievements: "本桌尚未颁发成就。",
      achievementRecipient: (player: string) => `获得者 ${player}`,
      achievementCorrectionTitle: "发起者成就修正",
      achievementSeat: "玩家",
      achievementDefinition: "成就",
      hiddenAchievement: "隐藏成就",
      addAchievement: "补发成就",
      revokeAchievement: "撤销成就",
      versionSpectrumTitle: "固定版本谱",
      versionSpectrumAriaLabel,
      scenarioVersionLabel,
      packageVersionLabel,
      cardTreeTitle: "纪念卡树",
      cardTreeBody: "选择任意已保存节点,包括仍可继续发展的分支。",
      unknownCard: "未命名卡",
      leafNode: "叶节点",
      branchNode: "分支节点",
      nodeMetadataLabel,
      unboundRuleVersion: "未绑定规则版本",
      versionSpectrumUnavailable: "未记录来源版本谱",
      needsAdaptation: "需要适配",
      derivedNode: "来自既有经历",
      enterWithNode: "用此节点入桌",
      workingCopyTitle: "桌侧工作副本",
      cardWorkbenchTitle: "角色卡工作台",
      cardWorkbenchBody: "在同一处完成卡助手对话、工作副本编辑、适配检查与就绪。",
      cardWorkbenchTabsLabel: "卡工作台移动视图",
      cardWorkbenchAssistantPane: "卡助手",
      cardWorkbenchSheetPane: "卡面",
      cardWorkbenchAssistantAria: "卡助手对话面板",
      cardWorkbenchSheetAria: "角色卡面板",
      cardAssistRounds: (rounds: number) => `${rounds} / 30 轮`,
      cardEditorModeLabel: "卡面编辑模式",
      cardEditorStructured: "结构化",
      cardEditorJson: "JSON",
      cardEditorJsonEscape: "JSON 逃生舱",
      cardEditorFieldInvalid: "字段值格式无效。",
      cardEditorNoFields: "当前卡面没有可结构化编辑的字段，请使用 JSON 逃生舱。",
      cardProvenanceTitle: "剧本预设来源（只读）",
      readinessStatusTitle: "就绪门禁",
      readinessReady: "已就绪",
      readinessPending: "尚未就绪",
      fitnessPassed: "卡面设定检查已通过",
      fitnessPending: "卡面设定检查将在就绪时执行",
      workingRevisionLabel: (revision: number) => `工作副本修订 ${revision}`,
      workingCopyContext: (nodeId: string, revision: number) => `来源 ${nodeId} · 修订 ${revision}`,
      saveWorkingCopy: "保存工作副本",
      chooseNodeFirst: "先从卡树选择一个节点。",
      adaptationTitle: "规则适配",
      targetVersion: "目标规则版本",
      chooseTargetVersion: "选择固定规则版本",
      versionLabel: (version: number) => `版本 ${version}`,
      noMigrationNotes: "没有迁移说明",
      proposeAdaptation: "让助手提出适配",
      confirmAdaptation: "确认适配",
      adaptationBusyGuard: "适配确认会撤回就绪,并保留当前修订上下文。",
      adaptationPrompt: "请基于当前剧本规则版本提出角色卡适配草案,只保存完整 JSON 卡面。",
      cardAssistTitle: "卡助手",
      cardAssistInput: "给卡助手的消息",
      sendCardAssist: "发送",
      youLabel: "你",
      assistantLabel: "助手",
      assistDraft: "助手草案",
      safetyTitle: "私密安全偏好",
      safetyPrivacy: "只有你能读回原文;主持人只会看到匿名合并条目。",
      safetyLabel: "安全偏好",
      saveSafety: "保存安全偏好",
      forkTitle: "复刻新卡树",
      forkSource: "源卡",
      forkName: "新卡名称",
      forkAction: "复刻卡",
      safetyMergedTitle: "匿名安全合并",
      safetyAnonymous: "列表不显示任何账号、座位或玩家归属。",
      noSafety: "当前没有已填写的安全偏好。",
      fitnessBlocked: "卡面设定检查未通过",
      fitnessIssuesTitle: "卡面设定问题",
      overrideFitness: "主持人放行",
      errors: {
        groupMembershipUnproven: "无法证明你参与过这个群，请先在群内使用桌功能。",
        groupNotWhitelisted: "目标群当前不在服务白名单中。",
        scenarioNotOpenable: "这个剧本当前不可在目标群开桌。",
        cardVersionMismatch: "角色卡规则版本不匹配；升卡向导将在下一期提供。",
        inviteNotAccepted: "请先接受邀请，再选择或创建角色卡。",
        groupConflict: "本群已有进行中的桌。",
        notActive: "这张桌当前不在进行中。",
        notSuspended: "这张桌当前没有挂起。",
        runValidationFailed: "剧本没有通过运行引擎校验，桌已退回就绪状态。",
        runValidationUnavailable: "规则引擎暂时不可用，桌已退回就绪状态，请稍后重试开始。",
        legacyRunActive: "本群还有进行中的旧版跑团，请先收尾旧团或换群。",
        departureMissing: "当前没有待确认的离场申请，或申请已经过期。",
        departureSelectionInvalid: "离场选择无效，请重新选择或填写自定义方式。",
        decisionPending: "当前已有另一项待裁决，请先完成它。",
        settlementMissing: "当前没有待确认的收尾选择，或选择已经过期。",
        settlementSelectionInvalid: "收尾选择无效，请重新选择或填写自定义方式。",
        notSettleable: "这张桌当前不能结团。",
        awardWindowClosed: "结团已超过七天，不能再修正成就。",
        invalidTableTransition: "这张桌的当前状态不允许执行该操作，请刷新桌信息后重试。",
        notReady: "仍有玩家未接受邀请、未选卡或未就绪。",
        tableFull: "这张桌已达到剧本人数上限。",
        cardUnfit: "卡面设定检查未通过,请修改后重试。",
        cardAssistExhausted: "卡助手已达到 30 轮上限。",
        cardAssistUnavailable: "卡助手暂时不可用,请稍后重试。",
        cardWorkingCopyChanged: "工作副本已被其他操作更新,请重新读取后再保存。",
        overrideStale: "玩家刚更新了卡面，请重新查看后再放行。",
        cardUpgradeTargetInvalid: "目标规则版本不在这张桌的固定版本谱中。",
        notFound: "没有找到这张桌，或你没有访问权限。",
        reopenChoiceRequired: "重开桌需要先在原桌快照与当前卡之间做出选择。",
      },
    },
    cards: {
      loadFailed: "卡库暂时无法读取，请稍后重试。",
      retryLoad: "重新读取",
      title: "个人卡库",
      body: "从你保存的角色卡出发，手动选择可见剧本版本并保存新的复刻卡。",
      loading: "正在读取个人卡库...",
      targetLoading: "正在读取目标剧本版本...",
      listTitle: "已保存角色卡",
      noCards: "还没有保存的角色卡。",
      cardId: (id: string) => `卡片 ID：${id}`,
      forkedFrom: (id: string | null) => `复刻来源：${id ?? "无"}`,
      retired: "已退役",
      detailLoading: "正在读取角色卡详情...",
      detailLoadFailed: "角色卡详情暂时无法读取，请稍后重试。",
      detailBody: "只读查看卡面、节点谱系与跨桌经历。",
      backToLibrary: "返回卡库",
      forkThisCard: "从此卡复刻",
      sheetTitle: "当前卡面",
      provenanceTitle: "剧本预设来源",
      lineageTitle: "节点谱系",
      experienceTitle: "经历章节",
      noExperience: "这张卡还没有记录经历章节。",
      nodeKind: (kind: string) => `节点 · ${kind}`,
      nodeId: (id: string) => `节点 ID：${id}`,
      scenarioVersion: (id: string) => `剧本版本：${id}`,
      nodeExperience: "节点经历",
      openSourceTable: "查看来源桌记录",
      rename: "改名",
      renamePlaceholder: "输入新的卡名",
      renameSuccess: "角色卡名称已更新。",
      retire: "退役卡片",
      unretire: "恢复使用",
      retireConfirmTitle: "确认退役角色卡",
      retireConfirmBody: (name: string) => `退役“${name}”后，这张卡不会再出现在入桌可用卡列表中；历史节点与入桌快照不受影响。`,
      retireConfirmAction: "确认退役",
      retireSuccess: "角色卡已退役。",
      unretireSuccess: "角色卡已恢复使用。",
      forkTitle: "手动复刻角色卡",
      sourceCard: "源卡",
      chooseSource: "选择源卡",
      targetScenario: "目标剧本",
      chooseScenario: "选择可见剧本",
      targetScenarioVersion: "目标剧本版本",
      chooseScenarioVersion: "选择精确剧本版本",
      targetRule: "目标规则版本",
      noRule: "无规则版本",
      name: "新卡名称",
      sheet: "JSON 卡面",
      versionLabel: (version: number) => `版本 ${version}`,
      packageVersionLabel,
      ruleVersionUnavailable: "规则版本信息暂不可用",
      submit: "保存复刻卡",
      busy: "正在保存...",
      success: "新的复刻卡已保存到个人卡库，源卡保持不变。",
      invalidJson: "卡面必须是合法的 JSON 对象。",
      errors: {
        targetInvalid: "目标规则版本不属于所选剧本版本。",
        notFound: "没有找到所选资源，或你没有访问权限。",
        actionFailed: "复刻没有成功，请检查输入后重试。",
        refreshFailed: "新的复刻卡已保存，但列表刷新失败；请稍后重试。",
        metadataFailed: "角色卡操作没有成功，请稍后重试。",
      },
    },
    canon: {
      title: "正史树",
      seriesFallback: "系列",
      loadFailed: "正史树暂时无法读取或更新。",
      conflict: "该节点仍有子节点，请先处理分支末端。",
      evolutionProfile: "系列默认演进档位",
      profileCard: "仅卡层",
      profileOverlay: "卡层与叠加层",
      profileFull: "全三层",
      noSummary: "未填写节点摘要",
      openable: "可开桌",
      currentMainline: "当前主线",
      advanceMainline: "推进主线",
      deleteNode: "删除叶节点",
      empty: "正史树还没有节点。",
      createNode: "新建正史节点",
      parentNode: "父节点",
      rootNode: "作为根节点",
      nodeTitle: "节点标题",
      nodeSummary: "节点摘要",
      createAction: "创建节点",
    },
    achievements: {
      title: "成就定义",
      body: "为系列或剧本设置可判定的公开与隐藏成就。",
      loadFailed: "成就定义暂时无法读取或更新。",
      seriesFallback: "系列",
      hiddenBadge: "隐藏成就",
      deleteAction: "删除",
      empty: "当前还没有成就定义。",
      createTitle: "创建成就",
      scope: "归属范围",
      name: "成就名称",
      condition: "达成条件",
      hidden: "设为隐藏成就",
      createAction: "创建",
      scenarioProfiles: "剧本演进档位",
      profileCard: "仅卡层",
      profileOverlay: "卡层与叠加层",
      profileFull: "全三层",
    },
  },
  routeLoading: "正在打开页面...",
  loadingWorkbench: "手稿工坊正在打开...",
  loadWorkbenchFailedTitle: "无法进入手稿工坊",
  conversationPlaceholder: "对话区重建中",
  workspacePlaceholder: "剧本区重建中",
  readyToSeal: "可以封包",
  pendingItems: (count: number) => `${count} 项待处理`,
  sealChecksRemaining: (count: number) => `封包前还有 ${count} 项检查`,
  mobileWorkbenchViews: "工作台视图",
  mobileChat: "对话",
  mobileWorkspace: "剧本",
  downloadEntry: "下载成果",
  restartWorkbench: "归档并重开",
  restartConfirm:
    "确定放弃当前工作台吗?当前内容会被归档(不再能继续编辑),然后为你新开一个空白工作台。",
  restartFailed: "重开工作台没有成功。",
  authorMeta: (ownerUserId: string, groupId: string) => `作者 ${ownerUserId} · 群 ${groupId}`,
  terminal: {
    sealed: "这个工作台已经封包。你可以下载成果；如果要继续写新版本，请重新创建工作台。",
    expired: "这个工作台已经过期。还能下载的成果请先下载；如果要继续创作，请重新创建工作台。",
    archived: "这个工作台已经归档。你可以下载保留的成果；如果要继续创作，请重新创建工作台。",
  },
  decision: {
    eyebrow: "作者决定",
    title: "待你拍板",
    alsoInChat: "这些事项也会出现在对话里,你可以在任一处理。",
    close: "关闭待处理项",
    empty: "当前没有待处理项。",
    staleNotice: "内容已变化，请重新查看后确认。",
    viewSource: "查看原文",
    discuss: "讨论",
    accept: "接受",
    reject: "拒绝",
    confirm: "确认",
    confirmDefault: "确认默认",
    confirmPlaceholder: "留空直接确认默认方案，或写下补充与修改意见。",
    submitAnswer: "提交回答",
    custom: "自定义",
    candidateConflict: "候选内容已经变化。原选择保留在表单中，请对照新内容后再次确认。",
    confirmNewCandidate: "确认新候选并提交",
    submitChoice: "提交选择",
  },
  chat: {
    pendingDecisionsTitle: "待你拍板",
    decisionSubmitted: "已提交,织机处理中。",
    welcome: "欢迎来到手稿工坊。把想创作的世界、剧本或规则告诉我,也可以先上传参考材料。",
    loadOlder: "加载更早的消息",
    workLogTitle: (count: number) => `工作日志 · ${count} 步`,
    updatedPrefix: "已更新:",
    thinking: "织机正在工作...",
    unstable: "连接不稳定,仍在重试",
    interrupted: "服务曾经中断，已经保存的成果仍然保留。你可以重新发送或换一种方式继续。",
    retry: "重试",
    composerPlaceholder: "把下一步想法写给织机",
    composerBusyPlaceholder: "织机正在工作,稍后可继续发送",
    currentAction: "当前动作",
    lastProgress: "最近进展",
    heartbeat: "服务心跳",
    recentCompleted: "最近完成",
    pauseTask: "请求暂停",
    pausing: "正在安全暂停",
    secondsAgo: (seconds: number) => `${seconds} 秒前`,
    noProgressYet: "等待第一个有效进展",
    send: "发送",
    upload: "上传材料",
    uploadFailed: "材料上传没有完成,请稍后重试。",
    withheldPlaceholder: "这一轮我没能把结果整理成能给你看的话。请再发一句,我会接着做。",
    withheldContinueLabel: "让织机继续",
    withheldContinueMessage: "请继续刚才没完成的整理。",
    contextSection: (title: string) => `章节:${title}`,
    contextMaterial: (title: string) => `材料:${title}`,
    contextReview: (title: string) => `确认项:${title}`,
    contextAttention: (title: string) => `正在回答:${title}`,
    materialReference: (title: string) => `资料:${title}`,
    materialReferencesLabel: "引用资料",
    materialReferenceWarning: (url: string, reason: string) =>
      `资料登记没有完成（${url}）：${reason}`,
    removeContext: "移除上下文",
    sectionPrefix: (title: string) => `关于章节《${title}》:`,
    reviewPrefix: (title: string) => `关于确认项《${title}》:`,
    optionTitle: (hint?: string) => hint || "作为下一条消息发送",
    noReply: "这轮没有公开回复。",
    elapsed: (seconds: number) => `已用 ${seconds} 秒`,
    longPasteNotice: "超长内容将自动存为材料供织机完整阅读。",
  },
  doc: {
    noReadableArtifact: "当前还没有可阅读的制品。",
    productTabsLabel: "制品",
    modeLabel: "文档模式",
    readingMode: "阅读",
    structureMode: "结构",
    search: "搜索文档",
    outline: "目录",
    outlineTitle: (title: string) => `${title}目录`,
    closeOutline: "关闭目录",
    searching: "正在搜索...",
    loadingBody: "正在读取正文...",
    loadFailed: (error: string) => `读取失败：${error}`,
    retry: "重试",
    readOnly: "只读",
    noVisibleNodes: "当前模式没有可显示的节点。",
    updating: "正在更新文档",
    searchResultsLabel: (title: string) => `${title}搜索结果`,
    searchResultsListLabel: (title: string) => `${title}搜索结果列表`,
    noSearchResults: "没有匹配的内容。",
    outlineLabel: (title: string) => `${title}目录`,
    rendererLoading: "正在整理视图...",
    graphSearch: "搜索节点或连线",
    relationGraph: "关系图",
    graphNodes: (count: number) => `节点 (${count})`,
    graphEdges: (count: number) => `连线 (${count})`,
    graphNodeAnchor: (title: string) => `节点 ${title}`,
    graphEdgeAnchor: (title: string) => `连线 ${title}`,
    tableSearch: "搜索目录",
    tableRowAnchor: (title: string) => `表格行 ${title}`,
    catalogResults: "目录结果",
    entityAnchor: (title: string) => `实体 ${title}`,
    annotateLine: (line: number) => `批注第 ${line} 行`,
    lineAnchor: (title: string, line: number) => `${title} 第 ${line} 行`,
    rewriteLine: (line: number) => `改写第 ${line} 行`,
    rewriteLineShort: "改",
    validationPassed: "检查通过",
    validationFailed: "检查未通过",
    validationIssueAnchor: (title: string) => `验证问题 ${title}`,
    annotateTarget: (title: string) => `批注${title}`,
    missingValue: "未填写",
    tabs: {
      document: "文档",
      materials: "材料",
      seal: "检查与封包",
    },
    dirtyDot: "有更新",
    journeyLabel: "创作旅程",
    journeyExtra: (count: number) => `另有 ${count} 项已确认`,
    journeyPending: (count: number) => `待拍板 ${count}`,
    roadmapProgress: (decided: number, visible: number) => `决定 ${decided}/${visible}`,
    roadmapExpand: "展开路线图",
    roadmapCollapse: "收起路线图",
    emptyDraft: "还没有草稿。先在左边告诉织机你想创作什么。",
    emptyDraftCard: "这里会随创作生长出剧本文档。先在左边和织机聊聊你的想法。",
    emptySection: "请选择一段草稿。",
    discussSection: "讨论这段",
    editSection: "修改",
    reviewDiscuss: "讨论",
    confirmSection: "确认本节",
    attentionZoneCount: (count: number) => `${count} 项`,
    attentionTypeChoice: "选择",
    attentionTypeQuestion: "问题",
    attentionTypeConfirmation: "确认",
    attentionTypeReview: "审阅",
    attentionAnswer: "回答",
    attentionConfirm: "确认默认",
    attentionDiscuss: "补充或修改",
    acceptReview: "接受",
    staleReviewNotice: "内容在你确认后被织机更新过,请重新过目",
    reconfirmReview: "查看并重新确认",
    editedReview: "已修改",
    rejectReview: "拒绝",
    requiredReview: "必须确认",
    optionalReview: "提醒",
    noEditableReview: "这段还没有可用于生成修改建议的确认项。请先让织机列出确认项,或在检查与封包里处理现有确认项。",
    backstageSummary: "案头数据(给织机看的工作参数,通常不用管)",
    structuralSummary: "结构细节",
    editHelp: "直接改写这段文字。提交后织机会把你的文字整理成结构化补丁。",
    editHelpConversational:
      "直接改写这段文字。提交后会作为一条消息交给织机,由它把改动落进草稿(工作日志可见)。",
    editSectionMessage: (title: string, text: string) => `请把《${title}》这一节改为:\n${text}`,
    editSubmit: "提交修改",
    editCancel: "收起",
    editEmpty: "请先写下要修改的内容。",
    editFailed: "修改建议没有生成。请稍后重试。",
    patchSent: "修改建议已交给织机整理。",
    materialsTitle: "参考材料",
    materialsNoFile: "还没有选择文件",
    materialUploadAction: "拖入或选择文件",
    materialUploadDisabled: "暂不能上传",
    materialUploadHint: "单个文件不超过 25MB；md、txt、json、yaml 等文本类文件可被织机完整分页阅读，图片和 PDF 暂不能直接解析。",
    materialUploadProgress: (fileName: string) => `${fileName} 正在上传`,
    materialUploadDone: (fileName: string) => `${fileName} 已加入材料区`,
    materialUploadFailed: (fileName: string) => `${fileName} 上传失败`,
    materialUploadTooLarge: (fileName: string) => `${fileName} 超过 25MB 上限`,
    materialUploadUnsupported: (fileName: string) => `${fileName} 暂不能直接读取；请转成 md/txt 或把内容粘贴进对话。`,
    materialsEmpty: "还没有参考材料。可以先上传文件,再在对话里引用。",
    materialUrlLabel: "添加链接",
    materialUrlPlaceholder: "https://example.com/source",
    materialUrlSubmit: "加入链接",
    materialUrlInvalid: "请填写有效的网页链接。",
    materialUrlAdded: "链接已加入材料区。",
    materialUrlFailed: "链接没有加入材料区，请稍后重试。",
    materialFileFallback: "来源文件",
    materialHash: (hash: string) => `校验:${hash.slice(0, 10)}`,
    materialHashPending: "校验待记录",
    materialRetention: (expiresAt: string) => `保留到 ${expiresAt}`,
    materialKindLabel: (kind?: string | null) =>
      ({
        url: "网页链接",
        file: "文件",
        "pasted-text": "粘贴文本",
        artifact: "制品",
      }[kind ?? ""] ?? "参考资料"),
    materialVerification: (status?: string | null) => {
      if (["verified", "validated", "recognized", "parsed"].includes(status ?? "")) {
        return "验证已通过";
      }
      if (["verification_failed", "rejected", "expired"].includes(status ?? "")) {
        return "验证未通过";
      }
      if (["importing", "pending"].includes(status ?? "")) {
        return "等待验证";
      }
      return "尚未验证";
    },
    materialLastRead: (lastRead?: { status?: string; kind?: string; truncated?: boolean }) => {
      if (!lastRead) {
        return "最近读取：尚未读取";
      }
      const status = lastRead.status === "readable" || lastRead.status === "read" ? "已读取" : "读取未完成";
      const suffix = lastRead.truncated ? " · 已截取" : "";
      return `最近读取：${status}${suffix}`;
    },
    materialSelected: "已引用",
    materialNotSelected: "未引用",
    attachMaterial: "引用",
    deselectMaterial: "取消选择",
    removeMaterial: "移除",
    materialCustody: "材料只在当前创作期内临时保存。重要文件请在本地长期保管。",
    sealTitle: "检查与封包",
    sealProductSelector: "选择封包类型",
    readinessLoading: "正在检查这类作品",
    resolvedDependenciesTitle: "将随包携带",
    readinessSummary: (confirmed: number, required: number, blockers: number, warnings: number) =>
      `已确认 ${confirmed}/${required} 项 · 阻塞 ${blockers} · 提醒 ${warnings}`,
    blockersTitle: "阻塞项",
    resolveBlocker: "去处理",
    noBlockers: "封包前必须处理的事项都已完成。",
    itemFallback: (index: number) => `条目 ${index}`,
    fileViewNote: "文件形态：封包时将写入成品的原始内容。",
    unboundReviewsTitle: "提醒项（不阻塞封包）",
    noUnboundReviews: "没有需要留意的提醒项。",
    patchTitle: "修改建议",
    noPatches: "没有待处理的修改建议。",
    patchItemTitle: (section: string) => `修改建议 · ${section}`,
    patchChangeCount: (count: number) => `将更新 ${count} 处内容`,
    patchOriginal: "原文",
    patchEdited: "改文",
    applyPatch: "应用",
    rejectPatch: "拒绝",
    remapPatch: "重新整理",
    patchApplied: "修改建议已应用。",
    patchRejected: "修改建议已拒绝。",
    patchRemapSent: "已请求重新整理修改建议。",
    operationFailed: "操作没有完成。请刷新页面后重试。",
    sealRequested: "已请求封包。",
    sealMaterialized: (versionId: string) => `作品库版本：${versionId}`,
    completeReleaseInformation: "完善发布信息",
    sealMaterializationFailed: "作品库版本生成失败；下载包仍然可用，请先下载包自存，并稍后重试。",
    sealAction: (productLabel: string) => `封包${productLabel}`,
    downloadsTitle: "下载成果",
    noDownloads: "封包完成后,成果会出现在这里。",
    downloadRetention: (expiresAt?: string) => `保留到 ${expiresAt ?? "当前创作期结束"}`,
  },
  anchor: {
    toolbarLabel: (title: string) => `${title}批注工具`,
    selectionTitle: (title: string) => `${title}选中文本`,
    discuss: "提出想法",
    requestChange: "建议修改",
    directPatch: "精确改写",
    editTitle: (title: string) => `精确改写 · ${title}`,
    rawPatch: "查看原始补丁",
    close: "关闭",
    editPreview: "修改预览",
    patchValidationFailed: "补丁检查未通过",
    sourceChanged: "原文已经变化。你的改写仍保留，请对照新内容后再次提交。",
    cancel: "取消",
    generatePreview: "生成修改预览",
    mapping: "正在映射",
    apply: "应用",
    applying: "正在应用",
  },
};

export const TECHNICAL_FIELD_KEYS = new Set([
  "id",
  "semanticId",
  "memberId",
  "jsonPointer",
  "contentHash",
  "revision",
  "version",
  "schema",
  "schemaVersion",
  "sourceEventIds",
  "sourceKey",
  "sourceKind",
]);

const fieldLabels: Record<string, string> = {
  authorText: "正文",
  summary: "摘要",
  playableDetail: "游玩细节",
  stakes: "赌注",
  agenda: "节奏目标",
  entryConditions: "进入条件",
  failureForward: "失败推进",
  clues: "线索",
  statusEffects: "状态变化",
  rulesRefs: "规则引用",
  clock: "时钟",
  outcome: "结局",
  endings: "结局",
  impact: "影响",
  name: "名称",
  role: "身份",
  goal: "目标",
  bonds: "羁绊",
  secrets: "秘密",
  location: "地点",
  trigger: "触发",
  description: "描述",
  notes: "备注",
  tone: "基调",
  hooks: "钩子",
  npcs: "人物",
  items: "条目",
  question: "问题",
  questions: "问题",
  prompt: "说明",
  difficulty: "难度",
  tier: "层级",
  mode: "模式",
  tags: "标签",
  title: "标题",
  beats: "节拍",
  root: "结构",
  from: "起点",
  to: "终点",
  source: "起点",
  target: "终点",
  type: "类型",
};

export function isTechnicalField(key: string): boolean {
  return TECHNICAL_FIELD_KEYS.has(key);
}

export function fieldLabel(key: string, value?: unknown): string {
  if (value && typeof value === "object" && !Array.isArray(value)) {
    for (const titleKey of ["title", "name", "label"]) {
      const candidate = (value as Record<string, unknown>)[titleKey];
      if (typeof candidate === "string" && candidate.trim()) {
        return candidate.trim();
      }
    }
  }
  return fieldLabels[key] ?? humanizeFieldKey(key);
}

export function humanizeFieldKey(key: string): string {
  return key
    .replace(/([a-z0-9])([A-Z])/g, "$1 $2")
    .replace(/[-_]/g, " ")
    .replace(/^./, (letter) => letter.toUpperCase());
}

const productLabels: Record<string, string> = {
  scenario: "剧本",
  "background-package": "背景资料包",
  "rule-package": "规则包",
};

const productDescriptions: Record<string, string> = {
  scenario: "剧本是可开团的完整故事,包含主持准备、玩家入口与对局推进内容。",
  "background-package": "背景资料包是可复用的世界设定库,供多个剧本共同引用。",
  "rule-package": "规则包是可复用的规则引擎与职业、法术、物品等内容扩展。",
};

const statusLabels: Record<string, string> = {
  active: "创作中",
  sealed: "已封包",
  expired: "已过期",
  archived: "已归档",
  open: "未决",
  proposed: "AI 默认待确认",
  decided: "已拍板",
  deferred: "搁置",
  "not-applicable": "不适用",
  upcoming: "未到期",
  draft: "草稿",
  drafted: "待查看",
  review: "待确认",
  shown: "已查看",
  accepted: "已接受",
  edited: "已按修改接受",
  rejected: "已拒绝",
  delegated: "交给织机处理",
  waived: "本次跳过",
  blocked: "需要处理",
  ready: "可以封包",
  mapped: "已生成改法",
  stale: "需要重新生成",
  "validation-failed": "检查未通过",
  validated: "已检查",
  verified: "已检查",
  uploaded: "已上传",
  stored: "已保存",
  importing: "导入中",
  attached: "已加入",
  applied: "已应用",
  recognized: "已识别",
  parsed: "已识别",
  unrecognized: "待识别",
  pending: "待处理",
  "not_bundle": "不是封包",
  event: "来源记录",
};

export const reviewStatusLabels: Record<string, string> = {
  unshown: "未查看",
  pending: "待确认",
  confirmed: "已确认",
  stale: "内容已更新",
  rejected: "已拒绝",
};

export const purposeLabels: Record<string, string> = {
  "author-section": "作者章节",
  "play-unit": "游玩单元",
  "rules-difficulty": "难度规则",
  "canon-group": "设定组",
  "relation-group": "关系组",
  "background-section": "背景章节",
  "rules-section": "规则章节",
  "content-batch": "内容批次",
  "package-section": "包章节",
  "rule-abi": "规则接口",
  schema: "数据结构",
  source: "源码文件",
  validation: "校验结果",
  "quality-summary": "质量摘要",
  "generation-contract": "生成边界",
  dependencies: "依赖",
  overrides: "覆盖",
  conflicts: "冲突",
};

export const attentionTypeLabels: Record<string, string> = {
  confirmation: "确认",
  "candidate-set": "选择",
  question: "回答",
  review: "审阅",
};

export const patchStatusLabel: Record<string, string> = {
  drafted: "正在整理",
  mapped: "已找到修改位置",
  ready: "可以应用",
  "validation-failed": "需要重新整理",
  stale: "草稿已更新，需要重新整理",
  applied: "已应用",
  rejected: "已忽略",
};

const sectionLabels: Record<string, string> = {
  premise: "世界基调",
  playerSetup: "玩家准备",
  accessPoints: "进入方式",
  strongStart: "开场钩子",
  difficultyPresets: "难度预设",
  statSchema: "属性格式",
  characters: "角色和势力",
  cast: "角色和势力",
  locations: "地点",
  factions: "势力",
  clues: "线索",
  timeline: "时间线",
  safety: "安全边界",
  beats: "剧情推进",
  scenes: "场景",
  canon: "设定一致性",
  glossary: "术语表",
  sources: "来源",
  entry: "入口",
  rulesDoc: "规则文档",
  rules: "规则说明",
  modules: "模块",
  mechanics: "机制",
  tables: "表格",
  examples: "示例",
  meta: "基础信息",
  uncategorized: "其他草稿内容",
  hardConstraints: "硬性约束",
  openQuestions: "待定问题",
  scope: "篇幅与规模",
  arcCandidates: "候选骨架",
  candidates: "候选方案",
  playerCharacterPolicy: "玩家角色约定",
  arc: "故事弧",
  designPressures: "设计压力",
  designPressuresPreview: "设计压力预览",
  invariants: "世界不变量",
  defaultTimeline: "默认时间线",
  sea: "世界烟火",
  nodeGraph: "地点网络",
  sideThreads: "支线",
  endingConditions: "结局走向",
  toneDial: "基调刻度",
  optionalRules: "可选规则",
  partySize: "游玩人数",
  castingOptions: "选角选项",
  worldLogic: "世界运行逻辑",
  contact: "接触方式",
  continuation: "续作衔接",
  intendedExperience: "预期体验",
  designNotesForAuthor: "设计笔记",
  milestoneStatus: "里程碑状态",
  canonConstraints: "正典约束",
  canonBoundary: "正典边界",
  entryPoint: "切入点",
  scopeAndPlayPromise: "规模与玩法承诺",
  playerAgencyPromise: "玩家能动性承诺",
  experienceAnchorCandidates: "体验锚候选",
  downstreamImplications: "后续影响",
  fact: "事实",
  canonResearchNote: "正典研究笔记",
  confirmedQuestions: "已确认问题",
  playerPromise: "玩家承诺",
  scopeChoice: "规模选择",
  coverage: "覆盖范围",
  endingBoundary: "结局边界",
  playLengthEstimate: "游玩时长估计",
  agency: "能动性",
  fantasy: "游玩幻想",
  scopeEnding: "规模结局",
  location: "地点",
  playImplications: "游玩影响",
  canonNotes: "正典笔记",
  mode: "模式",
  hardEdges: "硬边界",
  creativeImplications: "创作影响",
  absoluteRules: "绝对规则",
  dramaticUse: "戏剧用途",
  allowed: "允许",
  forbidden: "禁止",
  statement: "陈述",
  confirmedBy: "确认人",
  implications: "影响",
  "scope-budget": "规模预算",
  skeleton: "骨架方向",
  "beats-details": "节拍细节",
  "player-packaging": "玩家包装",
  hardDesiresFromAuthor: "作者硬性偏好",
  playerFantasy: "玩家幻想",
  initialLocation: "初始地点",
  canonFrame: "正典框架",
  baseWork: "原作基础",
  note: "笔记",
  source: "来源",
  contentMode: "内容模式",
  lethalityForPlayer: "玩家致命度",
  stancePreset: "立场预设",
  anchor: "锚点",
  type: "类型",
  sourceEventId: "来源记录",
  corePromise: "核心承诺",
  pitch: "提案",
  bestFor: "适合谁",
  summary: "摘要",
  description: "描述",
  notes: "备注",
  name: "名称",
  label: "名称",
  title: "标题",
  text: "内容",
  kind: "类别",
  status: "状态",
  id: "编号",
};

const reviewBlockLabels: Record<string, string> = {
  premise: "世界基调",
  cast: "角色和势力",
  locations: "地点",
  clues: "线索",
  beats: "剧情推进",
  scenes: "场景",
  canon: "设定一致性",
  rules: "规则说明",
};

type Blocker = Readiness["blockers"][number];
type BlockerLabelValue = string | ((blocker: Blocker) => string);

const reviewUnitTitle = (blocker: Blocker) => {
  const title = textValue(blocker.title);
  return title ? `「${title}」` : "有一项内容";
};

const blockerLabels: Record<string, BlockerLabelValue> = {
  unsupported_primary_product_type: "当前作品类型暂不能封包。",
  missing_product_draft: "还没有生成这类作品的草稿。",
  missing_required_review_block: "有必看的确认项还没有列出来，请让创世织机继续整理。",
  stale_review_block: "有确认项来自旧版本草稿，需要重新查看。",
  unshown_required_review_block: "有确认项还没有打开查看。",
  unconfirmed_required_review_block: "有确认项还没有接受、修改或拒绝。",
  unshown_required_review_unit: (blocker) =>
    `${reviewUnitTitle(blocker)}还没有在文档区查看，请打开确认。`,
  unconfirmed_required_review_unit: (blocker) =>
    `${reviewUnitTitle(blocker)}已经看过，还差你确认。`,
  stale_review_unit: (blocker) =>
    `${reviewUnitTitle(blocker)}的内容更新过，需要重新确认。`,
  rejected_review_unit: (blocker) =>
    `${reviewUnitTitle(blocker)}被拒绝了，修改后需要重新确认。`,
  draft_not_validated: "草稿还没有通过检查。",
  draft_validation_failed: "草稿检查未通过，需要先修改。",
  pending_review_in_draft: "草稿里还有待复核标记。",
  open_patch_proposal: "还有修改建议没有应用或拒绝。",
  material_expired: "有材料已过期，需要重新上传或登记。",
  unverified_selected_artifact: "有材料还没有通过检查。",
  unresolved_package_pin: "引用的设定包或规则包版本还没有找到。",
  missing_build_confirmation_ledger: "还没有建立创作确认清单。",
  invalid_build_confirmation_ledger_product: "创作确认清单不属于当前作品类型。",
  missing_build_milestone_confirmation: (blocker) =>
    `里程碑「${blockerMilestoneLabel(blocker)}」还没有与作者确认`,
  missing_build_required_confirmation: (blocker) =>
    `确认项「${blockerConfirmationLabel(blocker)}」还没有与作者确认`,
  open_build_clearance_item: "还有创作清单事项未关闭。",
  stale_build_confirmation: (blocker) => staleBuildConfirmationLabel(blocker),
  open_workspace_index_pending_fact: "案头索引里还有待定事实。",
  open_workspace_index_review_item: "案头索引里还有待复核事项。",
  missing_canon_fidelity_report: "还没有完成设定一致性核对。",
  canon_fidelity_report_not_passed: "设定一致性核对还没有通过。",
  canon_fidelity_open_blocking_issue: "设定一致性还有未解决的阻塞问题。",
  missing_playability_contract: "还没有确认玩法承诺",
  invalid_playability_contract: "玩法承诺记录不完整。",
  missing_play_unit_graph: "还没有整理剧本段落",
  invalid_play_unit_graph: "剧本段落结构记录不完整。",
  missing_worldgen_protocol: "生成引擎五件套还不完整",
  missing_generation_contract: "还没有记录随机生成边界",
  invalid_generation_contract: "随机生成边界记录不完整。",
  missing_semantic_gate_report: "还没有完成玩法质量检查",
  invalid_semantic_gate_report: "玩法质量检查记录不完整",
  stale_semantic_gate_report: "玩法质量检查来自旧版草稿，需要重新检查。",
  playability_blocking_issue: "有玩法质量问题必须处理",
  playability_ai_read_plan_omission: "准备或运行阶段读不到必要信息",
  agenda_open_item: "还有创作路线图里的决定未处理",
};

export function productTypeLabel(productType?: ProductType | string | null): string {
  if (!productType) {
    return "作品";
  }
  return productLabels[productType] ?? "作品";
}

export function productTypeDescription(productType?: ProductType | string | null): string {
  if (!productType) {
    return "";
  }
  return productDescriptions[productType] ?? "";
}

const nodeKindLabels: Record<string, string> = {
  document: "文档",
  section: "章节",
  "beat-tree": "节拍结构",
  beat: "节拍",
  scene: "场景",
  entities: "设定条目",
  catalog: "内容集",
  "catalog-item": "条目",
  "shard-catalog": "分片集",
  graph: "关系图",
  timeline: "时间线",
  markdown: "文稿",
  validation: "校验结果",
  examples: "示例",
  dependencies: "依赖",
  overrides: "覆盖",
  conflicts: "冲突",
  "source-file": "源码文件",
  protocol: "协议记录",
  record: "记录",
  custom: "自定义段落",
};

export function nodeKindLabel(nodeKind?: string | null): string {
  if (!nodeKind) {
    return "段落";
  }
  return nodeKindLabels[nodeKind] ?? "段落";
}

export function statusLabel(status?: string | null): string {
  if (!status) {
    return "未开始";
  }
  return statusLabels[status] ?? "待处理";
}

export function materialKindLabel(kind?: string | null): string {
  return workbenchCopy.doc.materialKindLabel(kind);
}

export function materialVerification(status?: string | null): string {
  return workbenchCopy.doc.materialVerification(status);
}

export function materialLastRead(lastRead?: {
  status?: string;
  kind?: string;
  truncated?: boolean;
}): string {
  return workbenchCopy.doc.materialLastRead(lastRead);
}

export function reviewStatusLabel(status?: string | null): string {
  if (!status) {
    return "待确认";
  }
  return reviewStatusLabels[status] ?? "待确认";
}

export function purposeLabel(purpose?: string | null): string {
  if (!purpose) {
    return "文档章节";
  }
  return purposeLabels[purpose] ?? "文档章节";
}

export function attentionTypeLabel(type?: string | null): string {
  if (!type) {
    return "审阅";
  }
  return attentionTypeLabels[type] ?? "审阅";
}

export function secondaryLabel(primary: string, secondary?: string | null): string | undefined {
  const primaryText = primary.trim();
  const secondaryText = secondary?.trim();
  if (!secondaryText || secondaryText === primaryText) {
    return undefined;
  }

  const repeatedPrefix = `${primaryText} - `;
  if (secondaryText.startsWith(repeatedPrefix)) {
    return secondaryText.slice(repeatedPrefix.length).trim() || undefined;
  }

  return secondaryText;
}

export function apiErrorMessage(message: string): string {
  if (
    message.includes("403") ||
    message.includes("401") ||
    message.includes("missing_owner_token") ||
    message.includes("invalid_owner_token") ||
    message.includes("token_stage_session_mismatch") ||
    message.includes("token_owner_mismatch") ||
    message.includes("owner mismatch") ||
    message.includes("stage session not found")
  ) {
    return "这条创作台链接无效或已经过期。请回到机器人私聊中使用最新链接。";
  }
  if (
    message.includes("410") ||
    message.includes("active_idle_expired") ||
    message.includes("sealed_retention_expired")
  ) {
    return "这个创作台已经超过保留时间，不能继续打开。请重新创建一个新的创作台。";
  }
  if (message.includes("workbench_read_only")) {
    return "这个创作台已经封包完成，只能查看和下载，不能继续修改。";
  }
  if (message.includes("task_in_progress")) {
    return "织机正在处理上一条消息。等这一轮完成后再继续操作。";
  }
  return "操作没有完成。请稍后重试；如果反复出现，请把当前时间和操作告诉维护者。";
}

export function sectionLabel(section?: string | null): string {
  if (!section) {
    return "正文段落";
  }
  const parts = section.split(/[./]/).filter(Boolean);
  const labels = parts.map((part) => sectionLabels[part] ?? reviewBlockLabels[part]);
  const knownLabels = labels.filter((label): label is string => Boolean(label));
  return knownLabels.length ? knownLabels.join(" - ") : section;
}

export function blockerLabel(blocker: Readiness["blockers"][number]): string {
  if (typeof blocker.message === "string" && blocker.message.trim()) {
    return blocker.message;
  }
  const reason = String(blocker.reason);
  const labelValue = blockerLabels[reason];
  const base =
    typeof labelValue === "function"
      ? labelValue(blocker)
      : labelValue ?? `还有一项内容需要处理(${reason})`;
  const blockType = typeof blocker.blockType === "string" ? reviewBlockLabels[blocker.blockType] : undefined;
  const status =
    typeof blocker.status === "string"
      ? reason.endsWith("_review_unit")
        ? reviewStatusLabel(blocker.status)
        : statusLabel(blocker.status)
      : undefined;
  const suffix = [blockType, status].filter(Boolean).join("，");
  return suffix ? `${base}（${suffix}）` : base;
}

function blockerMilestoneLabel(blocker: Blocker): string {
  return milestoneLabel(
    textValue(blocker.kind) ??
      textValue(blocker.milestone) ??
      textValue(blocker.confirmation) ??
      "未命名里程碑",
  );
}

function blockerConfirmationLabel(blocker: Blocker): string {
  return confirmationLabel(textValue(blocker.kind) ?? textValue(blocker.confirmation) ?? "未命名确认项");
}

function staleBuildConfirmationLabel(blocker: Blocker): string {
  if (textValue(blocker.milestone) || isJourneyMilestoneKind(textValue(blocker.kind))) {
    return `里程碑「${blockerMilestoneLabel(blocker)}」在草稿更新后需要重新确认`;
  }
  return `确认项「${blockerConfirmationLabel(blocker)}」在草稿更新后需要重新确认`;
}

function milestoneLabel(value: string): string {
  const normalized = normalizeMilestoneKind(value);
  return JOURNEY_MILESTONES.find((milestone) => milestone.key === normalized)?.label ?? confirmationLabel(normalized);
}

function isJourneyMilestoneKind(value?: string): boolean {
  if (!value) {
    return false;
  }
  const normalized = normalizeMilestoneKind(value);
  return JOURNEY_MILESTONES.some((milestone) => milestone.key === normalized);
}

function normalizeMilestoneKind(value: string): string {
  const normalized = value.replace(/_/g, "-");
  const aliases: Record<string, string> = {
    "scope-budget": "scope-budget",
    "diverse-skeleton": "skeleton",
    "default-timeline": "timeline",
    "beats-details-sea": "beats-details",
    "player-packaging": "player-packaging",
  };
  return aliases[normalized] ?? normalized;
}

function confirmationLabel(value: string): string {
  const labels: Record<string, string> = {
    "difficulty-presets": "难度预设",
    "rules-full-mechanics": "完整规则机制",
    "background-package-scope": "背景包范围",
    "background-package-canon-contents": "背景包正典内容",
    "background-package-hard-constraints": "背景包硬性约束",
    "background-package-canon-fidelity": "背景包设定一致性",
    "rule-package-input-scope": "规则包输入范围",
    "rule-package-mechanics-full": "规则包完整机制",
    "rule-package-content-catalog-runtime-extensible": "规则包内容目录",
    "rule-package-worked-examples-coverage": "规则包示例覆盖",
    "rule-package-overrides-conflicts": "规则包覆盖与冲突",
  };
  return labels[value] ?? milestoneLabelFallback(value);
}

function milestoneLabelFallback(value: string): string {
  return sectionLabel(value).replace(/\s+/g, " ");
}

function textValue(value: unknown): string | undefined {
  return typeof value === "string" && value.trim() ? value.trim() : undefined;
}

export function terminalStatusGuidance(status?: string | null): string {
  if (status === "sealed") {
    return workbenchCopy.terminal.sealed;
  }
  if (status === "expired") {
    return workbenchCopy.terminal.expired;
  }
  if (status === "archived") {
    return workbenchCopy.terminal.archived;
  }
  return "";
}
