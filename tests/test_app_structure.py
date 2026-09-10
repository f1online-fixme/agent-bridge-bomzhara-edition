def test_catchall_mount_is_last():
    """Если кто-то добавит маршрут ПОСЛЕ монта '/' — он будет нем.
    Тест ловит это на этапе pytest, а не в рантайме через 405."""
    from server.main import app
    last = app.router.routes[-1]
    assert type(last).__name__ == "Mount", \
        "catch-all StaticFiles mount обязан быть последним маршрутом в main.py"