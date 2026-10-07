def test_decorative_rejected():
    from server.router.validate import validate
    assert any(i.code == "decorative" for i in validate(
        "@local New-Item C:\\temp\\x.txt → красная карточка → пин ✓;"))

def test_decorative_quoted_is_data():
    from server.router.validate import validate
    assert validate('echo "→"') == []
    assert validate('Write-Output "✓ done"') == []
    # вне кавычек — по-прежнему декор, защита не ослаблена
    assert any(i.code == "decorative" for i in validate('✓ previous result → done'))