import logging

from trpg_service.logging_setup import configure_logging


def test_configure_logging_is_idempotent():
    root = logging.getLogger()
    before = list(root.handlers)

    configure_logging()
    first = list(root.handlers)
    configure_logging()
    second = list(root.handlers)

    assert len(second) == len(first)
    for handler in root.handlers[len(before) :]:
        root.removeHandler(handler)
