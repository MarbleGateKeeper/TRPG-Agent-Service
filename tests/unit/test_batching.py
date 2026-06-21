from trpg_service.floor.batching import TurnBatcher


def test_messages_enter_one_open_batch():
    batcher = TurnBatcher()

    batcher.add_message("run_1", "msg_1")
    batch = batcher.add_message("run_1", "msg_2")

    assert batch.status == "open"
    assert batch.message_ids == ["msg_1", "msg_2"]


def test_go_settles_open_batch():
    batcher = TurnBatcher()
    batcher.add_message("run_1", "msg_1")

    settled = batcher.settle("run_1", trigger="go")

    assert settled.status == "submitted"
    assert settled.trigger == "go"
    assert settled.message_ids == ["msg_1"]
