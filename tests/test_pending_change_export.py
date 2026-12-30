import DBrun
import sync_service
import json
import os


class _FakeConn:
    def __init__(self, in_transaction):
        self.in_transaction = in_transaction


def test_do_export_pending_changes_waits_for_commit(monkeypatch):
    app = object.__new__(DBrun.SubstationApp)
    app.conn = _FakeConn(in_transaction=True)
    app.db_path = "dummy.db"
    app._export_scheduled = True

    scheduled = []
    exported = []

    monkeypatch.setattr(
        DBrun.Clock,
        "schedule_once",
        lambda fn, timeout=0: scheduled.append((fn, timeout)),
    )
    monkeypatch.setattr(
        app,
        "_export_pending_changes",
        lambda show_popup=False: exported.append(show_popup),
    )

    app._do_export_pending_changes()

    assert exported == []
    assert len(scheduled) == 1
    assert app._export_scheduled is True

    callback, _timeout = scheduled.pop()
    app.conn.in_transaction = False
    callback(None)

    assert exported == [False]
    assert app._export_scheduled is False


def test_keep_mine_conflict_resolution_skips_missing_local_record(monkeypatch):
    app = object.__new__(DBrun.SubstationApp)
    app.conn = None

    resolved = []

    monkeypatch.setattr(
        app,
        "_load_conflict_context",
        lambda filename: (_ for _ in ()).throw(RuntimeError("missing local row")),
    )
    monkeypatch.setattr(
        app,
        "_mark_conflict_resolved",
        lambda filename, resolution: resolved.append((filename, resolution)),
    )

    result = app._apply_conflict_resolution("conflict.jsonl", "keep_mine")

    assert result == {"filename": "conflict.jsonl"}
    assert resolved == [("conflict.jsonl", "keep_mine")]


def test_export_pending_changes_appends_to_daily_user_file(tmp_path, monkeypatch):
    app = object.__new__(DBrun.SubstationApp)
    app.db_path = str(tmp_path / "main.db")
    app._pending_changes = [
        {"operation": "insert", "table": "substations", "data": {"id": 1}}
    ]
    app._update_sync_button_status = lambda: None

    sync_root = tmp_path / "sync_root"
    monkeypatch.setattr(
        sync_service, "resolve_sync_root", lambda _db_path: str(sync_root)
    )
    monkeypatch.setattr(sync_service, "get_sync_device_id", lambda: "device-1")
    monkeypatch.setattr(DBrun, "get_current_user", lambda: {"name": "Test User"})

    first_path = app._export_pending_changes(show_popup=False)

    app._pending_changes = [
        {"operation": "update", "table": "substations", "data": {"id": 1}}
    ]
    second_path = app._export_pending_changes(show_popup=False)

    assert first_path == second_path

    with open(first_path, "r", encoding="utf-8") as fh:
        rows = [line.strip() for line in fh if line.strip()]

    assert len(rows) == 2


def test_sync_has_pending_work_detects_changed_pending_file_with_same_name(
    tmp_path, monkeypatch
):
    app = object.__new__(DBrun.SubstationApp)
    app.db_path = str(tmp_path / "main.db")
    app._pending_changes = []

    sync_root = tmp_path / "sync_root"
    pending_dir = sync_root / "inbox" / "pending"
    logs_dir = sync_root / "logs"
    pending_dir.mkdir(parents=True, exist_ok=True)
    logs_dir.mkdir(parents=True, exist_ok=True)

    pending_file = pending_dir / "desktop_20261230_Test_User.jsonl"
    pending_file.write_text('{"operation":"insert"}\n', encoding="utf-8")
    stat_before = os.stat(str(pending_file))
    fingerprint_before = {
        "size": int(stat_before.st_size),
        "mtime_ns": int(
            getattr(
                stat_before,
                "st_mtime_ns",
                int(stat_before.st_mtime * 1_000_000_000),
            )
        ),
    }

    local_tracker_path = tmp_path / "local_tracker.json"
    local_tracker_path.write_text(
        json.dumps(
            {
                pending_file.name: {
                    "status": "accepted",
                    **fingerprint_before,
                }
            }
        ),
        encoding="utf-8",
    )
    (logs_dir / ".processed_files.json").write_text(
        json.dumps({pending_file.name: {"status": "accepted"}}),
        encoding="utf-8",
    )

    # Simulate appending new changes to the same daily file name.
    pending_file.write_text(
        '{"operation":"insert"}\n{"operation":"update"}\n',
        encoding="utf-8",
    )

    monkeypatch.setattr(
        sync_service, "resolve_sync_root", lambda _db_path: str(sync_root)
    )
    monkeypatch.setattr(
        sync_service,
        "resolve_local_sync_tracker_path",
        lambda _sync_root: str(local_tracker_path),
    )

    assert app._sync_has_pending_work() is True
