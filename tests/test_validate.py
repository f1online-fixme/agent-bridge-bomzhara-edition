def test_decorative_rejected():
    from server.router.validate import validate
    assert any(i.code == "decorative" for i in validate(
        "@local New-Item C:\\temp\\x.txt → красная карточка → пин ✓;"))