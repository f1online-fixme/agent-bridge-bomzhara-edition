from server.router.pipeline import PlanItem
from server.router.policy import Decision
from server.state.store import ApprovalStore


def _item(action="confirm_id", target="vps1", rewritten="ssh ... 'x'"):
    return PlanItem(target, rewritten, Decision("reversible", action, "fallback"))


def test_lifecycle():
    st = ApprovalStore()
    ap = st.add("raw cmd", _item())
    assert st.get(ap.id) is ap and len(st.view()) == 1
    assert st.view()[0]["code"] == ap.code and st.view()[0]["rewritten"] == "ssh ... 'x'"
    assert st.pop(ap.id).id == ap.id
    assert st.get(ap.id) is None and st.view() == []


def test_update_marks_edited():
    st = ApprovalStore()
    ap = st.add("old", _item(action="confirm"))
    st.update(ap.id, "new raw", _item(action="confirm_id"))
    p = st.get(ap.id)
    assert p.raw == "new raw" and p.action == "confirm_id" and p.edited


def test_codes_unique_and_clear():
    st = ApprovalStore()
    a, b = st.add("x", _item()), st.add("y", _item())
    assert a.code != b.code and a.id != b.id
    assert st.clear() == 2 and st.view() == []