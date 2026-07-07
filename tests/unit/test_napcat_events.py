from trpg_service.adapters.napcat.deliveries import action_for_delivery
from trpg_service.adapters.napcat.onebot_events import normalize_event
from trpg_service.floor.delivery_plan import Delivery


def test_normalize_group_message_event():
    event = {
        "post_type": "message",
        "message_type": "group",
        "group_id": 100,
        "user_id": 200,
        "message_id": 300,
        "raw_message": "/join",
    }

    normalized = normalize_event(event)

    assert normalized.kind == "message"
    assert normalized.scope == "group"
    assert normalized.group_id == "100"
    assert normalized.user_id == "200"
    assert normalized.text == "/join"


def test_normalize_private_message_event():
    event = {
        "post_type": "message",
        "message_type": "private",
        "user_id": 200,
        "message_id": 301,
        "raw_message": "secret",
    }

    normalized = normalize_event(event)

    assert normalized.scope == "private"
    assert normalized.group_id is None
    assert normalized.text == "secret"


def test_normalize_self_message_is_not_user_message():
    event = {
        "post_type": "message",
        "message_type": "group",
        "self_id": 200,
        "group_id": 100,
        "user_id": 200,
        "message_id": 302,
        "raw_message": "bot echo",
    }

    normalized = normalize_event(event)

    assert normalized.kind == "self-message"
    assert normalized.scope == "group"
    assert normalized.user_id == "200"
    assert normalized.text == ""


def test_normalize_message_event_reads_onebot_segments_when_raw_message_missing():
    event = {
        "post_type": "message",
        "message_type": "group",
        "group_id": 100,
        "user_id": 200,
        "message_id": 302,
        "message": [
            {"type": "text", "data": {"text": "I inspect "}},
            {"type": "at", "data": {"qq": "300"}},
            {"type": "text", "data": {"text": " and share this clue"}},
            {"type": "image", "data": {"file": "clue.png"}},
        ],
    }

    normalized = normalize_event(event)

    assert normalized.text == "I inspect [at:300] and share this clue [image:clue.png]"


def test_normalize_message_marks_at_segment_targeting_self():
    event = {
        "post_type": "message",
        "message_type": "group",
        "self_id": 300,
        "group_id": 100,
        "user_id": 200,
        "message_id": 302,
        "message": [
            {"type": "at", "data": {"qq": "300"}},
            {"type": "text", "data": {"text": " 把存档发群里"}},
        ],
    }

    normalized = normalize_event(event)

    assert normalized.mentions_self is True


def test_normalize_message_does_not_mark_other_at_segments_as_self():
    event = {
        "post_type": "message",
        "message_type": "group",
        "self_id": 300,
        "group_id": 100,
        "user_id": 200,
        "message_id": 302,
        "message": [
            {"type": "at", "data": {"qq": "999"}},
            {"type": "text", "data": {"text": " what do you think?"}},
        ],
    }

    normalized = normalize_event(event)

    assert normalized.mentions_self is False


def test_normalize_attachment_segment_prefers_url_for_material_indexing():
    event = {
        "post_type": "message",
        "message_type": "group",
        "group_id": 100,
        "user_id": 200,
        "message_id": 303,
        "message": [
            {"type": "text", "data": {"text": "Use this handout "}},
            {
                "type": "image",
                "data": {
                    "file": "handout.png",
                    "url": "https://example.test/handout.png",
                },
            },
        ],
    }

    normalized = normalize_event(event)

    assert normalized.text == "Use this handout [image:https://example.test/handout.png]"


def test_normalize_image_segment_extracts_structured_attachment():
    event = {
        "post_type": "message",
        "message_type": "group",
        "group_id": 100,
        "user_id": 200,
        "message_id": 401,
        "message": [
            {"type": "text", "data": {"text": "看这张图"}},
            {
                "type": "image",
                "data": {
                    "file": "clue.png",
                    "url": "https://example.test/clue.png",
                    "summary": "[图片]",
                },
            },
        ],
    }

    normalized = normalize_event(event)

    assert normalized.text == "看这张图 [image:https://example.test/clue.png]"
    assert normalized.attachments == [
        {
            "kind": "image",
            "segmentIndex": 1,
            "fileId": None,
            "fileName": "clue.png",
            "url": "https://example.test/clue.png",
            "path": None,
            "sizeBytes": None,
            "rawData": {
                "file": "clue.png",
                "url": "https://example.test/clue.png",
                "summary": "[图片]",
            },
        }
    ]


def test_normalize_file_segment_extracts_file_id_and_name():
    event = {
        "post_type": "message",
        "message_type": "group",
        "group_id": 100,
        "user_id": 200,
        "message_id": 402,
        "message": [
            {"type": "text", "data": {"text": "角色卡在这里"}},
            {
                "type": "file",
                "data": {
                    "file_id": "napcat-file-1",
                    "file_name": "character.pdf",
                    "size": 1234,
                },
            },
        ],
    }

    normalized = normalize_event(event)

    assert normalized.text == "角色卡在这里 [file:character.pdf]"
    assert normalized.attachments[0]["kind"] == "file"
    assert normalized.attachments[0]["fileId"] == "napcat-file-1"
    assert normalized.attachments[0]["fileName"] == "character.pdf"
    assert normalized.attachments[0]["sizeBytes"] == 1234


def test_normalize_attachment_size_rejects_bool_and_negative_values():
    event = {
        "post_type": "message",
        "message_type": "group",
        "group_id": 100,
        "user_id": 200,
        "message_id": 403,
        "message": [
            {"type": "image", "data": {"file": "flag.png", "size": True}},
            {"type": "file", "data": {"file_name": "bad.pdf", "file_size": -1}},
        ],
    }

    normalized = normalize_event(event)

    assert normalized.attachments[0]["sizeBytes"] is None
    assert normalized.attachments[1]["sizeBytes"] is None


def test_normalize_attachment_segment_reads_nested_file_url_for_material_indexing():
    event = {
        "post_type": "message",
        "message_type": "group",
        "group_id": 100,
        "user_id": 200,
        "message_id": 305,
        "message": [
            {"type": "text", "data": {"text": "Use this file "}},
            {
                "type": "file",
                "data": {
                    "file_name": "clue-notes.pdf",
                    "file_id": "napcat-file-1",
                    "file": {
                        "url": "https://example.test/clue-notes.pdf",
                        "name": "clue-notes.pdf",
                    },
                },
            },
        ],
    }

    normalized = normalize_event(event)

    assert normalized.text == "Use this file [file:https://example.test/clue-notes.pdf]"


def test_normalize_attachment_segment_preserves_filename_when_no_url_available():
    event = {
        "post_type": "message",
        "message_type": "group",
        "group_id": 100,
        "user_id": 200,
        "message_id": 306,
        "message": [
            {"type": "text", "data": {"text": "The handout is "}},
            {
                "type": "file",
                "data": {
                    "file_name": "sealed-wing-map.pdf",
                    "file_id": "napcat-file-2",
                },
            },
        ],
    }

    normalized = normalize_event(event)

    assert normalized.text == "The handout is [file:sealed-wing-map.pdf]"


def test_normalize_message_event_prefers_segments_when_raw_message_has_cq_attachment():
    event = {
        "post_type": "message",
        "message_type": "group",
        "group_id": 100,
        "user_id": 200,
        "message_id": 304,
        "raw_message": "Use this handout [CQ:image,file=handout.png]",
        "message": [
            {"type": "text", "data": {"text": "Use this handout "}},
            {
                "type": "image",
                "data": {
                    "file": "handout.png",
                    "url": "https://example.test/handout.png",
                },
            },
        ],
    }

    normalized = normalize_event(event)

    assert normalized.text == "Use this handout [image:https://example.test/handout.png]"


def test_delivery_to_group_action():
    delivery = Delivery(kind="table-public", table_id="table_1", text="hello")

    frame = action_for_delivery(delivery, group_id="100", user_id_by_seat={})

    assert frame["action"] == "send_group_msg"
    assert frame["params"]["group_id"] == 100
    assert frame["params"]["message"] == "hello"


def test_private_delivery_without_binding_is_not_action():
    delivery = Delivery(kind="seat-private", table_id="table_1", seat_key="s2", text="secret")

    frame = action_for_delivery(delivery, group_id="100", user_id_by_seat={})

    assert frame is None
