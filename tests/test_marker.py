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

def test_collapse_cr_keeps_last_nonempty_segment():
    """Финальный '\\r' без содержимого после него (просто возврат курсора)
    не должен стирать уже напечатанные реальные данные строки — баг именно
    так и терял вывод wmic."""
    from server.terminal.marker import _collapse_cr
    line = "some real data here\r   \r"   # последний сегмент — пустой/пробелы
    assert _collapse_cr(line).strip() == "some real data here"

    # старый корректный кейс — прогресс-бар, где финальный сегмент И ЕСТЬ
    # настоящее содержимое — не должен сломаться
    progress = "frame1\rframe2\rframe3 final"
    assert _collapse_cr(progress) == "frame3 final"    
    
def test_clean_strips_progress_bar_lines():
    from server.terminal.marker import clean_output
    piece = ("result1\r\n"
             "[Выполнено 0/2+                                        ]\r\n"
             "Unregister-ScheduledTask ... -Confirm:$false\r\n"
             "[Выполнено 2/2                                         ]\r\n"
             "cleanup done\r\n"
             "BRIDGE> ")
    lines = clean_output(piece, command="")
    assert "[Выполнено" not in "\n".join(lines)
    assert lines == ["result1", "Unregister-ScheduledTask ... -Confirm:$false", "cleanup done"]    
    
def test_guess_none_ps_prompt():
    assert guess_prompt("PS C:\\Users\\me> ") is None

def test_clean_strips_marker_glued_to_output():
    """v0.5.6: маркер должен удаляться, даже если он приклеен к выводу.
    Такое бывает с curl, который не ставит \\n в конце."""
    from server.terminal.marker import clean_output
    piece = '[{".id":"*1","address":"192.168.88.6/24"}]__RDY_662dd32cf9c3ab28_0__\nBRIDGE> '
    result = clean_output(piece, "curl -sk -u 'admin:admin' http://192.168.88.6/rest/ip/address")
    assert result == ['[{".id":"*1","address":"192.168.88.6/24"}]']    