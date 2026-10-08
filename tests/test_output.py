from server.terminal.marker import clean_output
from server.terminal.vt import OutputCapture, strip_ansi


def test_capture_positions_survive_prune():
    cap = OutputCapture(max_chars=100)
    cap.feed(b"x" * 150)
    assert len(cap) == 150
    assert cap.since(150) == ""
    cap.feed(b"__BRIDGE_READY__")
    assert cap.since(150) == "__BRIDGE_READY__"


def test_capture_multibyte_split():
    cap = OutputCapture()
    cap.feed("кири".encode()[:5])     # ки + первый байт 'р'
    cap.feed("рилица".encode()[1:])   # второй байт 'р' + "илица"
    assert cap.since(0) == "кирилица"


def test_strip_ansi():
    assert strip_ansi("\x1b[32mOK\x1b[0m\r\n\x1b]0;title\x07") == "OK\r\n"
    

def test_clean_strips_wrapper_echo_and_marker():
    piece = ('BRIDGE> $LASTEXITCODE = $null\r\n'
             'Get-Date\r\n'
             '$rc = if ($?) { 0 }; Write-Output "__RDY_abc_${rc}__"\r\n'
             '2025-01-01\r\n'
             '__RDY_0123456789abcdef_0__\r\n'
             'BRIDGE> ')
    assert clean_output(piece, "Get-Date") == ["2025-01-01"]


def test_clean_keeps_wrapped_echo_fragments():
    piece = 'BRIDGE> ' + 'A' * 100 + 'B' * 20 + '\r\nresult\r\n'
    lines = clean_output(piece, 'A' * 100 + 'B' * 20)
    assert lines == ["result"]

    
def test_clean_strips_prompt_prefixes_and_continuations():
    piece = ('BRIDGE> $LASTEXITCODE = $null\r\n'
             'PS C:\\x> Write-Output "hi"\r\n'
             '>> \r\n'
             'hi\r\n')
    assert clean_output(piece, 'Write-Output "hi"') == ["hi"]


def test_clean_drops_marker_echo_anywhere():
    piece = 'result\r\nBRIDGE> $rc = if ($?) { 0 }; Write-Output "__RDY_ab_${rc}__"\r\n'
    assert clean_output(piece, "whatever") == ["result"]
    
def test_clean_drops_wrapped_echo_fragments():
    n = "0123456789abcdef"
    from server.terminal.wrapper import build_wrapped
    w = "".join(build_wrapped('Write-Output "one-line"', n).split())
    piece = f"{w[:40]}\r\n{w[40:80]}\r\none-line\r\n__RDY_{n}_0__\r\n"
    assert clean_output(piece, 'Write-Output "one-line"', n) == ["one-line"]

def test_clean_keeps_output_matching_command_arg():
    """Вывод = подстрока обёртки (секрет в команде) не должен съедаться."""
    from server.terminal.wrapper import build_wrapped
    n = "0123456789abcdef"
    cmd = "Write-Output 123456:AAEXAMPLE-token"
    w = "".join(build_wrapped(cmd, n).split())
    mid = len(w) // 2
    piece = f"{w[:mid]}\r\n{w[mid:]}\r\n123456:AAEXAMPLE-token\r\n__RDY_{n}_0__\r\nBRIDGE> "    
    assert clean_output(piece, cmd, n) == ["123456:AAEXAMPLE-token"]

def test_capture_prune_returns_only_kept():
    cap = OutputCapture(max_chars=100)
    cap.feed(b"a" * 60)
    cap.feed(b"b" * 60)   # всего 120, должно обрезаться
    # после prune kept <= 100; since(0) вернёт kept, dropped потерян
    s = cap.since(0)
    assert len(s) <= 100
    assert s.endswith("b" * 60)   # хвост сохранён
    # а с позиции 120 — пусто
    assert cap.since(120) == ""    