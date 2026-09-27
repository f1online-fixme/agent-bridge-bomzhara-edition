from server.terminal.wrapper import build_wrapped, find_marker, new_nonce


def test_structure():
    n = new_nonce()
    w = build_wrapped("Get-Date", n)
    assert w.count("\n") == 1 and w.endswith("\n")   # ровно одна строка!
    assert "Invoke-Expression -Command 'Get-Date'" in w
    assert n in w


def test_nonce_random():
    assert new_nonce() != new_nonce()
    assert len(new_nonce()) == 16


def test_echo_line_not_detected():
    """Эхо содержит литеральное ${rc} — детект должен промолчать."""
    n = new_nonce()
    assert find_marker(build_wrapped("Get-Date", n), n) is None


def test_executed_marker_detected():
    n = "0123456789abcdef"
    text = f"some output\n__RDY_{n}_7__\nBRIDGE> "
    assert find_marker(text, n) == 7


def test_wrong_nonce_ignored():
    text = "out\n__RDY_deadbeefdeadbeef_0__\n"
    assert find_marker(text, "0123456789abcdef") is None


def test_crlf_normalized():
    assert find_marker("__RDY_0123456789abcdef_2__\r\n", "0123456789abcdef") == 2


def test_embedded_marker_ignored():
    """Маркер не в начале строки (случайно в выводе) не матчится."""
    text = "prefix __RDY_0123456789abcdef_0__ suffix\n"
    assert find_marker(text, "0123456789abcdef") is None
    
def test_single_quotes_escaped():
    w = build_wrapped("Write-Output 'hi'", "0123456789abcdef")
    assert "''hi''" in w

    
def test_eap_stop_present():
    w = build_wrapped("Get-Date", "0123456789abcdef")
    assert "ErrorActionPreference = 'Stop'" in w


def test_marker_glued_to_prior_output_detected():
    """winrs.exe и подобные пишут последнюю строку без завершающего \\n —
    маркер приклеивается к чужому тексту, а не начинает свою строку."""
    n = "0123456789abcdef"
    text = f"some tool output with no trailing newline__RDY_{n}_1__\nBRIDGE> "
    assert find_marker(text, n) == 1
    

def test_progress_preference_suppressed():
    """Test-NetConnection и подобные рисуют Write-Progress-индикатор,
    перезаписывающий одну и ту же строку экрана через \\r — наш линейный
    лог вывода этого не понимает и копит все кадры перерисовки как текст.
    Подавляем прогресс на время команды, чтобы этот мусор не появлялся."""
    w = build_wrapped("Get-Date", "0123456789abcdef")
    assert "ProgressPreference = 'SilentlyContinue'" in w
    
    
def test_negative_exit_code_detected():
    """wsl.exe --help и подобные мета-флаги WSL возвращают
    $LASTEXITCODE = -1 — маркер обязан парсить и отрицательные коды,
    иначе такие команды никогда не считаются завершёнными."""
    assert find_marker("__RDY_0123456789abcdef_-1__\nBRIDGE> ", "0123456789abcdef") == -1