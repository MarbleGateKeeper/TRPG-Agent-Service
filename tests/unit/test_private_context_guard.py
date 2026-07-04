from trpg_service.floor.audience import AudienceEnvelope
from trpg_service.runners.private_context_guard import apply_private_context_leak_gate
from trpg_service.runners.run_turn_output import RunTurnOutput


def test_private_context_guard_blocks_short_cjk_private_phrase():
    output = RunTurnOutput(
        envelopes=[AudienceEnvelope(kind="public", text="Lin reveals 红钥匙.")]
    )

    guarded = apply_private_context_leak_gate(
        output,
        private_context={"seatNotes": "红钥匙"},
    )

    assert [envelope.kind for envelope in guarded.envelopes] == ["gm-only"]
    assert "红钥匙" not in guarded.envelopes[0].text


def test_private_context_guard_allows_revealed_private_phrase():
    output = RunTurnOutput(
        envelopes=[AudienceEnvelope(kind="public", text="Lin reveals 红钥匙.")]
    )

    guarded = apply_private_context_leak_gate(
        output,
        private_context={"seatNotes": "红钥匙"},
        revealed=("红钥匙",),
    )

    assert guarded is output


def test_private_context_guard_blocks_short_high_signal_token():
    output = RunTurnOutput(
        envelopes=[AudienceEnvelope(kind="public", text="The code is A17.")]
    )

    guarded = apply_private_context_leak_gate(
        output,
        private_context={"seatNotes": "A17"},
    )

    assert [envelope.kind for envelope in guarded.envelopes] == ["gm-only"]
    assert "A17" not in guarded.envelopes[0].text


def test_private_context_guard_ignores_single_common_short_fragment():
    output = RunTurnOutput(
        envelopes=[AudienceEnvelope(kind="public", text="A public door opens.")]
    )

    guarded = apply_private_context_leak_gate(
        output,
        private_context={"seatNotes": "门"},
    )

    assert guarded is output
