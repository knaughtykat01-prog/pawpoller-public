"""SEC100 (2): a desktop that pulls its server's database got the server's waiting sends too. The server still sends
them, and the desktop runs its own scheduler, so both could send. The staged copy now leaves them to the server."""
import sqlite3
from pathlib import Path

import config
from database import comment_queries, posting_queries
from database.db import get_connection
from mirror import core


def test_a_desktop_never_claims_the_servers_waiting_send(tmp_path):
    conn = get_connection()
    conn.execute("INSERT INTO posting_queue (story_name, chapter_index, platform) VALUES ('Sample_Story', 0, 'fa')")
    conn.execute("INSERT INTO posting_queue (story_name, chapter_index, platform, requires) "
                 "VALUES ('Sample_Story', 1, 'ib', 'desktop')")
    conn.execute("INSERT INTO paired_comments (owner_kind, owner_ref, platform, status, next_try_at) "
                 "VALUES ('story', 'Sample_Story', 'fa', 'failed', '2020-01-01T00:00:00Z')")
    conn.commit()
    conn.close()
    server_copy = tmp_path / "server.db"
    core.snapshot_database(Path(config.DB_PATH), server_copy)

    desktop = tmp_path / "desktop" / "pawpoller.db"
    desktop.parent.mkdir()
    assert core.stage_pending_snapshot(desktop, server_copy.read_bytes())["ok"]
    assert core.hold_pulled_sends(desktop) == 3
    assert core.apply_pending_snapshot(desktop)["applied"]

    c = sqlite3.connect(str(desktop))
    c.row_factory = sqlite3.Row
    try:
        assert posting_queries.get_pending_queue(c, runtime_mode="desktop") == []
        assert len(posting_queries.get_pending_queue(c, runtime_mode="server")) == 2    # still listed as waiting
        assert comment_queries.claim_due(c, "2030-01-01T00:00:00Z") == []
        assert c.execute("SELECT status FROM paired_comments").fetchone()[0] == "failed"    # Retry by hand stays
    finally:
        c.close()
