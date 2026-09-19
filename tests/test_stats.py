from server.router.policy import SessionStats

def test_stats_counters():
    s = SessionStats()
    s.record("cmd1", 0); s.record("cmd2", 1); s.record("cmd2", 1)
    v = s.view()
    assert v["total"] == 3 and v["errors"] == 2 and v["repeats"] == 1

def test_stats_reset():
    s = SessionStats()
    s.record("x", 0); s.reset()
    assert s.view()["total"] == 0 and s.view()["repeats"] == 0