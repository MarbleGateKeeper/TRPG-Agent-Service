import logging


_CONFIGURED_FLAG = "_trpg_service_logging_configured"


def configure_logging(level: int = logging.INFO) -> None:
    root = logging.getLogger()
    if getattr(root, _CONFIGURED_FLAG, False):
        return
    handler = logging.StreamHandler()
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
    )
    root.addHandler(handler)
    if root.level > level or root.level == logging.NOTSET:
        root.setLevel(level)
    setattr(root, _CONFIGURED_FLAG, True)
