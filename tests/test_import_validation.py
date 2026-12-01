import json
from contextlib import contextmanager

from backend import import_data


def test_import_file_replaces_existing_match_rows_before_reimport(tmp_path, monkeypatch):
    source = tmp_path / "match.json"
    source.write_text(json.dumps({"info": {}}), encoding="utf-8")
    statements = []
    meta = {
        "match_id": "match-123",
        "season": "IPL 2024",
        "match_type": "T20",
        "venue": "Wankhede",
        "city": "Mumbai",
    }

    class FakeConnection:
        def execute(self, sql, params=()):
            statements.append((sql, params))

    @contextmanager
    def fake_session():
        yield FakeConnection()

    monkeypatch.setattr(import_data, "_parse_match_meta", lambda *_args: meta)
    monkeypatch.setattr(import_data, "_parse_innings", lambda *_args: ([{"ball": 1}], {}, []))
    monkeypatch.setattr(import_data, "_resolve_teams", lambda *_args: None)
    monkeypatch.setattr(import_data, "db_session", fake_session)
    monkeypatch.setattr(import_data, "insert_match", lambda _meta: True)
    monkeypatch.setattr(import_data, "upsert_venue", lambda _venue: True)
    monkeypatch.setattr(import_data, "insert_ball", lambda *_args: None)
    monkeypatch.setattr(import_data, "insert_player_registry", lambda *_args: None)
    monkeypatch.setattr(import_data, "insert_innings_powerplays", lambda *_args: None)

    result = import_data.import_file(source)

    assert result["status"] == "imported"
    assert statements[0] == (
        "SELECT pg_advisory_xact_lock(hashtext(%s)::bigint)",
        ("match-123",),
    )
    deleted_tables = [
        sql.split("DELETE FROM ", 1)[1].split(" ", 1)[0]
        for sql, _params in statements
        if sql.startswith("DELETE FROM ")
    ]
    assert deleted_tables == [
        "ball_by_ball",
        "player_match_stats",
        "player_registry",
        "innings_powerplays",
    ]


def test_import_folder_reports_duplicate_match_ids_without_importing_twice(tmp_path, monkeypatch):
    first = tmp_path / "first.json"
    second = tmp_path / "second.json"
    first.write_text(json.dumps({"info": {}}), encoding="utf-8")
    second.write_text(json.dumps({"info": {}}), encoding="utf-8")
    imported_files = []

    monkeypatch.setattr(
        import_data,
        "_parse_match_meta",
        lambda _data, _path: {"match_id": "match-123"},
    )

    def fake_import_file(filepath, **_kwargs):
        imported_files.append(filepath.name)
        return {
            "match_id": "match-123",
            "status": "imported",
            "balls": 120,
            "players": 22,
            "message": "Imported",
        }

    monkeypatch.setattr(import_data, "import_file", fake_import_file)

    report = import_data.import_folder(tmp_path, dry_run=True)

    assert imported_files == ["first.json"]
    assert report["total"] == 2
    assert report["imported"] == 1
    assert report["duplicates"] == 1
    assert report["files"][1]["status"] == "duplicate"
