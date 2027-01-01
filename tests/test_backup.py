"""The decisions file brings every one of the owner's tables back, even to an empty database.
Invented data only, in a temporary folder."""

import pytest

from contacts import backup, db, gender, kinds, places


@pytest.fixture
def fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA", tmp_path)
    monkeypatch.setattr(db, "DB", tmp_path / "fresh.db")
    con = db.connect()
    yield con
    con.close()


@pytest.mark.parametrize("table", sorted(backup.OWNER_TABLES))
def test_every_table_of_the_decisions_file_exists_after_restoring_to_an_empty_database(fresh, table):
    backup.restore(fresh, {"tables": {table: {"columns": ["created_at"], "rows": []}}})
    assert table in backup._tables(fresh)


def test_what_the_owner_said_about_a_person_survives_a_new_database(fresh, tmp_path, monkeypatch):
    kinds.ensure_schema(fresh)
    gender.ensure_owner_schema(fresh)
    places.ensure_owner_schema(fresh)
    iid = db.identity_id(fresh, "email", "ana.souza@exemplo.example")
    fresh.execute("INSERT INTO owner_kind(identity_id, kind, created_at) VALUES (?, 'pessoa', 1)", (iid,))
    fresh.execute("INSERT INTO owner_gender(identity_id, gender, created_at) VALUES (?, 'f', 1)", (iid,))
    fresh.execute("INSERT INTO owner_place(identity_id, mode, text, created_at) VALUES (?, 'place', 'Vila Inventada', 1)", (iid,))
    saved = backup.export(fresh)

    fresh.commit()
    monkeypatch.setattr(db, "DB", tmp_path / "other.db")
    other = db.connect()
    try:
        db.identity_id(other, "email", "outra@exemplo.example")   # so the ids are not the same
        backup.restore(other, saved)
        for table, column, value in (("owner_kind", "kind", "pessoa"), ("owner_gender", "gender", "f"),
                                     ("owner_place", "text", "Vila Inventada")):
            assert other.execute(f"SELECT i.value, t.{column} FROM {table} t JOIN identities i ON i.id = t.identity_id"
                                 ).fetchall() == [("ana.souza@exemplo.example", value)]
    finally:
        other.close()
