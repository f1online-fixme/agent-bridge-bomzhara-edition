from server.terminal.marker import guess_prompt
from server.terminal.wrapper import mask_markers


def test_mask():
    assert mask_markers("a\n__RDY_0123456789abcdef_0__\nb") == "a\n__RDY_*_0__\nb"


def test_guess_confirm():
    g = guess_prompt("Some installer\nProceed with installation? [Y/n]")
    assert g and g.kind == "confirm"


def test_guess_password():
    g = guess_prompt("root@203.0.113.10's password:")
    assert g and g.kind == "password"


def test_guess_pager():
    g = guess_prompt("long text\n(END)")
    assert g and g.kind == "pager"


def test_guess_free_text():
    g = guess_prompt("Enter port number [1-65535]:")
    assert g and g.kind == "free_text"


def test_guess_none():
    assert guess_prompt("BRIDGE> ") is None
    assert guess_prompt("") is None