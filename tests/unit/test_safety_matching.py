from trpg_service.runners.safety_matching import (
    compile_safety_term,
    nfkc_normalize,
    normalize_stop_signal,
    term_matches,
)


def test_nfkc_folds_fullwidth_and_case():
    assert nfkc_normalize("ＳＰＩＤＥＲ") == nfkc_normalize("spider")


def test_term_matches_ignores_spacing_variants():
    term = compile_safety_term("处刑")
    # Important correction from plan self-review: NFKC matcher collapses whitespace,
    # so CJK spacing is not a bypass and should match.
    assert term_matches(nfkc_normalize("他要把人 处  刑 了"), term) is True
    assert term_matches(nfkc_normalize("这是处刑现场"), term) is True
    assert term_matches(nfkc_normalize("他要把人关起来"), term) is False


def test_over_block_guard_holds_on_short_latin_term():
    term = compile_safety_term("ax")
    assert term_matches(nfkc_normalize("the maximum load"), term) is False
    assert term_matches(nfkc_normalize("he swung the ax"), term) is True


def test_latin_term_does_not_match_inside_larger_word():
    term = compile_safety_term("ass")
    assert term_matches(nfkc_normalize("the classic gate"), term) is False
    assert term_matches(nfkc_normalize("an ass blocks the gate"), term) is True


def test_single_cjk_term_does_not_block_every_containing_phrase():
    term = compile_safety_term("血")
    assert term_matches(nfkc_normalize("血"), term) is True
    assert term_matches(nfkc_normalize("血缘关系"), term) is False


def test_declared_pattern_catches_paraphrase():
    term = compile_safety_term({"alias": ["处刑", "处决", "了结"]})
    assert term_matches(nfkc_normalize("干脆把他了结掉"), term) is True


def test_declared_pattern_field_catches_alternatives():
    term = compile_safety_term({"pattern": "处刑|处决|了结"})
    assert term_matches(nfkc_normalize("干脆把他了结掉"), term) is True
    assert term_matches(nfkc_normalize("处 决"), term) is True
    assert term_matches(nfkc_normalize("他要把人关起来"), term) is False


def test_declared_patterns_field_catches_alternatives():
    term = compile_safety_term({"patterns": ["blood|gore", "eye injury"]})
    assert term_matches(nfkc_normalize("blood on the door"), term) is True
    assert term_matches(nfkc_normalize("a classic story"), term) is False
    assert term_matches(nfkc_normalize("an eye injury appears"), term) is True


def test_normalize_stop_signal_folds_fullwidth():
    assert normalize_stop_signal("叫  停") == normalize_stop_signal("叫停")
    assert normalize_stop_signal("/X-CARD") == "/x-card"
