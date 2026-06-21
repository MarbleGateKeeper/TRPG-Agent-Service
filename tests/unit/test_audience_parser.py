from trpg_service.floor.audience import parse_audience_text


def test_parse_public_private_gm_and_controls():
    text = (
        "〔公开〕Door opens.\n"
        "〔私·s2〕You recognize the ring.\n"
        "〔仅GM〕trace stays hidden.\n"
        "〔待·s1,s3〕\n"
        "〔毕〕\n"
        "〔阶段毕〕"
    )

    envelopes = parse_audience_text(text)

    assert envelopes[0].kind == "public"
    assert envelopes[0].text == "Door opens."
    assert envelopes[1].kind == "private"
    assert envelopes[1].seat_keys == ["s2"]
    assert envelopes[2].kind == "gm-only"
    assert envelopes[3].control == "wait"
    assert envelopes[3].seat_keys == ["s1", "s3"]
    assert envelopes[4].control == "turn-finished"
    assert envelopes[5].control == "phase-finished"


def test_unlabeled_text_defaults_to_public():
    envelopes = parse_audience_text("Plain narration.")

    assert len(envelopes) == 1
    assert envelopes[0].kind == "public"
    assert envelopes[0].text == "Plain narration."
