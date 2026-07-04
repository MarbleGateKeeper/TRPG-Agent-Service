from trpg_service.prompt_safety import contains_unsafe_prompt_string


def test_slash_alone_is_not_unsafe():
    assert not contains_unsafe_prompt_string("设定/世界观")
    assert not contains_unsafe_prompt_string("and/or")


def test_path_shapes_are_unsafe():
    for value in [
        r"C:\x\y",
        "/etc/passwd",
        "../up",
        r"\\share\x",
        "a/b/c.txt",
    ]:
        assert contains_unsafe_prompt_string(value)
