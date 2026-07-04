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
NAPCAT_UNBOUND_PRIVATE_GUIDANCE = (
    "我还没有和你建立跑团上下文。请先在群里使用 /prepare world 参与准备，"
    "或在开团后使用 /enter world 进入跑团，再来私聊我。"
)
RUN_WITHHELD_PUBLIC_NOTICE = (
    "GM 正在整理这一段叙事，本轮暂不推进，请稍后再试或重新描述行动。"
)


def build_workbench_owner_link_message(owner_url: str) -> str:
    return (
        f"{BUILD_WORKBENCH_OWNER_LINK_PREFIX}{owner_url}\n"
        f"{BUILD_WORKBENCH_OWNER_LINK_SUFFIX}"
    )


def build_workbench_seal_notification(title: str, product_type: str) -> str:
    return BUILD_WORKBENCH_SEAL_NOTIFICATION_TEMPLATE.format(
        title=title,
        product_type=product_type,
    )
