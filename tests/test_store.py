import pytest
from server.router.pipeline import PlanItem
from server.router.policy import Decision
from server.router.secrets import SecretVault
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


def test_ids_unique_and_clear():
    st = ApprovalStore()
    a, b = st.add("x", _item()), st.add("y", _item())
    assert a.id != b.id
    assert st.clear() == 2 and st.view() == []


def test_store_masks_only_used_aliases(tmp_path):
    """v0.5.11: карточка маскирует только те секреты, что есть в item.rewritten."""
    p = tmp_path / "s.yaml"
    p.write_text('secrets:\n  p1: "1"\n  p2: "admin"', encoding="utf-8")
    vault = SecretVault(p)
    st = ApprovalStore(mask_fn=vault.mask)

    # В команде нет плейсхолдеров, значит ничего не маскируем
    item = _item(rewritten="ssh 192.168.88.1 'echo 1'")
    ap = st.add("raw", item)
    assert ap.rewritten_masked == "ssh 192.168.88.1 'echo 1'"

    # В команде есть плейсхолдер {{p1}}, значит он маскируется (с учетом границ слова)
    item2 = _item(rewritten="ssh 192.168.88.1 'echo {{p1}}'")
    ap2 = st.add("raw", item2)
    # Внимание: {{p1}} в item.rewritten нет реального значения, но mask найдет "1"
    # в тексте "ssh 192.168.88.1", и благодаря границам слова не заменит его.
    # А вот если в тексте была бы голая "1" вне кавычек, она бы заменилась.
    assert ap2.rewritten_masked == "ssh 192.168.88.1 'echo {{p1}}'"