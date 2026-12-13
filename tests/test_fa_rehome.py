"""FAREHOME: FA pieces left under a removed account move to a new account with the same user name, on the
operator's OK only.

The poll reads them every time and counts them nowhere, because the upsert keeps the old account id. The account
list says how many; the list route shows them; the move route moves only pieces it still lists. A Never post account
is never a source or a target. Stand-in names and ids only.
"""
import pytest
from fastapi.testclient import TestClient

import config
from database.db import get_connection
from tests.test_frontend_runs import _offline, _tooling_missing, _Watched, app_url, browser  # noqa: F401  (fixtures)

OLD, NEW, OTHER = 901, None, 903


def _piece(conn, sid, account_id, username="SecondFur"):
    conn.execute("INSERT INTO fa_submissions (submission_id, title, username, account_id, posted_at) "
                 "VALUES (?, ?, ?, ?, '2026-03-03')", (sid, f"Piece {sid}", username, account_id))
    conn.execute("INSERT INTO fa_snapshots (submission_id, account_id, polled_at, views) VALUES (?, ?, '2026-03-04', 5)",
                 (sid, account_id))


@pytest.fixture
def setup():
    conn = get_connection()
    new = conn.execute("INSERT INTO accounts (platform, label, handle, enabled, is_default, sort_order) "
                       "VALUES ('fa', 'Again', 'secondfur', 1, 0, 0)").lastrowid
    conn.execute("INSERT INTO accounts (platform, label, handle, enabled, is_default, sort_order) "
                 "VALUES ('fa', 'Other', 'thirdfur', 1, 0, 0)")
    other = conn.execute("SELECT account_id FROM accounts WHERE handle = 'thirdfur'").fetchone()[0]
    _piece(conn, 71, OLD)                                  # the removed account's, same name: listed
    _piece(conn, 72, OLD)
    _piece(conn, 73, other, username="SecondFur")         # under an account that still exists: never listed
    _piece(conn, 74, OLD, username="ThirdFur")            # another name: never listed
    conn.commit()
    yield conn, new
    conn.close()


def _client():
    from dashboard import app
    return TestClient(app, client=("127.0.0.1", 50000))


def test_the_list_names_only_the_removed_accounts_pieces_with_this_name(setup):
    conn, new = setup
    c = _client()
    fa = next(a for a in c.get("/api/accounts", params={"platform": "fa"}).json()["accounts"] if a["account_id"] == new)
    assert fa["fa_rehome"] == 2
    assert sorted(p["submission_id"] for p in c.get(f"/api/accounts/{new}/fa-rehome").json()["pieces"]) == [71, 72]


def test_moving_takes_the_numbers_along_and_only_what_is_listed(setup):
    conn, new = setup
    r = _client().post(f"/api/accounts/{new}/fa-rehome", json={"ids": [71, 73, 74, 999]})
    assert r.json() == {"moved": 1}, "73 and 74 aren't listed, 999 doesn't exist"
    rows = dict(conn.execute("SELECT submission_id, account_id FROM fa_submissions").fetchall())
    assert rows[71] == new and rows[72] == OLD and rows[74] == OLD and rows[73] != new
    assert conn.execute("SELECT account_id FROM fa_snapshots WHERE submission_id = 71").fetchone()[0] == new
    assert _client().get(f"/api/accounts/{new}/fa-rehome").json()["pieces"][0]["submission_id"] == 72


def test_another_live_accounts_numbers_for_the_piece_stay(setup):
    """REHOMESNAP: snapshots were moved by submission id alone, so a live account's own rows for it moved too."""
    conn, new = setup
    other = conn.execute("SELECT account_id FROM accounts WHERE handle = 'thirdfur'").fetchone()[0]
    conn.execute("INSERT INTO fa_snapshots (submission_id, account_id, polled_at, views) VALUES (71, ?, '2026-03-05', 9)",
                 (other,))
    conn.commit()
    assert _client().post(f"/api/accounts/{new}/fa-rehome", json={"ids": [71]}).json() == {"moved": 1}
    rows = conn.execute("SELECT polled_at, account_id FROM fa_snapshots WHERE submission_id = 71 ORDER BY polled_at").fetchall()
    assert [tuple(r) for r in rows] == [("2026-03-04", new), ("2026-03-05", other)]


def test_a_never_post_account_is_never_a_source_or_a_target(setup):
    conn, new = setup
    config.save_settings({"never_post_account_ids": [new]})
    assert _client().get(f"/api/accounts/{new}/fa-rehome").json() == {"pieces": []}
    assert _client().post(f"/api/accounts/{new}/fa-rehome", json={"ids": [71]}).json() == {"moved": 0}
    config.save_settings({"never_post_account_ids": [OLD]})
    assert _client().get(f"/api/accounts/{new}/fa-rehome").json() == {"pieces": []}, "an old Never post id stays put"


def test_a_stranger_cannot_move_them_on_an_open_install(setup, monkeypatch):
    conn, new = setup
    monkeypatch.setattr(config, "is_dashboard_auth_required", lambda: False)
    from dashboard import app
    r = TestClient(app, raise_server_exceptions=False).post(f"/api/accounts/{new}/fa-rehome", json={"ids": [71]})
    assert r.status_code == 403
    assert conn.execute("SELECT account_id FROM fa_submissions WHERE submission_id = 71").fetchone()[0] == OLD


ROW = """async () => {
    const host = document.createElement('div');
    host.innerHTML = Accounts._accountRow({ account_id: 5, platform: 'fa', label: 'Again', handle: 'secondfur', enabled: 1,
                                            fa_rehome: 2, stats: null }, '#888');
    document.body.appendChild(host);
    const calls = [];
    API.faRehomeList = async (id) => { calls.push(['list', id]); return { pieces: [
        { submission_id: 71, title: '<b>Piece 71</b>', posted_at: '2026-03-03' }, { submission_id: 72, title: 'Piece 72', posted_at: '' }] }; };
    API.faRehome = async (id, ids) => { calls.push(['move', id, ids]); return { moved: ids.length }; };
    Accounts._refresh = () => calls.push('refresh');
    const before = host.innerText;
    await Accounts._showRehome(host, '5');
    const listed = host.innerText, bolds = host.querySelectorAll('li b').length;
    host.querySelector('[data-rehome-go]').click();
    await new Promise(r => setTimeout(r, 50));
    host.remove();
    return { before, listed, bolds, calls };
}"""


@pytest.mark.skipif(bool(_tooling_missing()), reason=_tooling_missing() or "ok")
def test_the_card_lists_them_first_and_moves_only_on_ok(browser, app_url):  # noqa: F811
    tab = _Watched(browser, app_url, {"width": 390, "height": 844})
    try:
        tab.open("#/platforms")
        r = tab.page.evaluate(ROW)
        assert "2 pieces from an earlier FurAffinity account with this name are stored apart" in r["before"]
        assert r["calls"][0] == ["list", "5"], "listed before anything moves"
        assert "<b>Piece 71</b>" in r["listed"] and r["bolds"] == 0, "a title is text"
        assert "Move these 2 to this account" in r["listed"]
        assert r["calls"][1:] == [["move", "5", [71, 72]], "refresh"]
    finally:
        tab.close()
