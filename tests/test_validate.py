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

def test_select_string_pattern_with_arrow_not_decorative():
    from server.router.validate import validate
    assert validate('Select-String "→" file.txt') == []
    assert validate('grep "✓" log.txt') == []
    
def test_carriage_return_is_multiline():
    from server.router.validate import validate
    assert any(i.code == "multiline" for i in validate("echo hi\rrm -rf /"))    
    
def test_tail_uppercase_F_is_infinite():
    from server.router.validate import validate
    assert any(i.code == "infinite" for i in validate("tail -F /var/log/syslog"))    
    
def test_arrow_after_closing_quote_is_decor():
    from server.router.validate import validate
    assert any(i.code == "decorative" for i in validate('echo "ok" → end'))    