def test_catchall_mount_is_last():
    """Если кто-то добавит маршрут ПОСЛЕ монта '/' — он будет нем.
    Тест ловит это на этапе pytest, а не в рантайме через 405."""
    from server.main import app
    last = app.router.routes[-1]
    assert type(last).__name__ == "Mount", \
        "catch-all StaticFiles mount обязан быть последним маршрутом в main.py"

def test_no_routes_after_catchall_mount():
    from server.main import app
    from starlette.routing import Mount, Route
    seen_mount = False
    for r in app.router.routes:
        if seen_mount:
            assert not isinstance(r, Route), \
                f"маршрут {r.path} зарегистрирован после catch-all mount"
        if isinstance(r, Mount):
            seen_mount = True
    assert seen_mount, "catch-all StaticFiles mount отсутствует"        