import io
import json
import os
import tarfile

from partridge import parts as parts_mod
from partridge.db import get_db


def test_create_backup_archive_matches_backup_sh(tmp_path):
    db_file = tmp_path / "parts.sqlite"
    db_file.write_bytes(b"sqlite-bytes")

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "ds1.pdf").write_bytes(b"%PDF-1.4")

    xml_file = tmp_path / "class.xml"
    xml_file.write_text("<hierarchy/>", encoding="utf-8")

    archive_path = parts_mod._create_backup_archive(
        str(db_file), str(data_dir), str(xml_file)
    )
    try:
        with tarfile.open(archive_path, "r:gz") as tar:
            names = set(tar.getnames())
            assert "tmp/parts.sqlite" in names
            assert "tmp/data" in names
            assert "tmp/data/ds1.pdf" in names
            assert "tmp/class.xml" in names
    finally:
        if os.path.exists(archive_path):
            os.unlink(archive_path)


def test_check_datasheet_url_local_and_invalid(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "LM358.pdf").write_bytes(b"pdf")

    ok = parts_mod._check_datasheet_url("/data/LM358.pdf", str(data_dir))
    assert ok["ok"] is True
    assert ok["status"] == "OK"

    missing = parts_mod._check_datasheet_url("/data/missing.pdf", str(data_dir))
    assert missing["ok"] is False
    assert missing["status"] == "MISSING"

    traversal = parts_mod._check_datasheet_url("/data/../../etc/passwd", str(data_dir))
    assert traversal["ok"] is False
    assert traversal["status"] == "MISSING"

    invalid = parts_mod._check_datasheet_url("not-a-url", str(data_dir))
    assert invalid["ok"] is False
    assert invalid["status"] == "INVALID"


def test_utilities_routes(app, client, auth, tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "ok.pdf").write_bytes(b"pdf")
    app.config["DATA_DIR"] = str(data_dir)

    assert client.get("/utilities").status_code == 302

    auth.login()

    with app.app_context():
        db = get_db()
        db.execute(
            "CREATE TABLE IF NOT EXISTS partstest ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, type TEXT, class INTEGER, qty INTEGER, "
            "pkg TEXT, manuf TEXT, partnum TEXT, cost TEXT, location TEXT, "
            "description TEXT, notes TEXT, url TEXT)"
        )
        db.execute(
            "INSERT INTO partstest (type, class, qty, pkg, manuf, partnum, cost, location, description, notes, url) "
            "VALUES ('OpAmp', 0, 2, 'DIP', 'TI', 'LM358', '0.50', 'B1', 'Dual opamp', '', '/data/ok.pdf')"
        )
        db.execute(
            "INSERT INTO partstest (type, class, qty, pkg, manuf, partnum, cost, location, description, notes, url) "
            "VALUES ('Missing', 0, 1, 'DIP', '', '', '0.10', 'B2', 'Missing ds', '', '/data/missing.pdf')"
        )
        db.commit()

    resp = client.get("/utilities")
    assert resp.status_code == 200
    assert b"Database Backup" in resp.data
    assert b"Datasheet Deadlink Checker" in resp.data

    # Backup download
    resp = client.post("/utilities/backup")
    assert resp.status_code == 200
    assert "attachment" in resp.headers.get("Content-Disposition", "")
    with tarfile.open(fileobj=io.BytesIO(resp.data), mode="r:gz") as tar:
        names = set(tar.getnames())
        assert "tmp/parts.sqlite" in names
        assert "tmp/data/ok.pdf" in names

    # Deadlink check
    resp = client.post("/utilities/check-links")
    assert resp.status_code == 200
    assert b"1 OK" in resp.data
    assert b"1 broken/error" in resp.data
    assert b"MISSING" in resp.data

    # Export CSV
    resp = client.get("/utilities/export?format=csv")
    assert resp.status_code == 200
    assert "text/csv" in resp.headers.get("Content-Type", "")
    assert b"OpAmp" in resp.data
    assert b"LM358" in resp.data

    # Export JSON
    resp = client.get("/utilities/export?format=json")
    assert resp.status_code == 200
    exported = json.loads(resp.data.decode("utf-8"))
    assert len(exported) == 2
    assert exported[0]["type"] == "OpAmp"

    # Import CSV with column aliases and one invalid row to skip
    csv_bytes = (
        "Name,Category,Quantity,Package,MPN,Unit Price,Location\n"
        "10k Resistor,resistor.surface mount,100,0805,RC0805,$0.01,A1\n"
        ",connector,5,TH,,0.10,A2\n"
    ).encode("utf-8")
    resp = client.post(
        "/utilities/import",
        data={"import_file": (io.BytesIO(csv_bytes), "parts.csv")},
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert b"Imported 1 part(s) (1 row(s) skipped)." in resp.data

    # Import JSON round-trip
    json_bytes = json.dumps([
        {"type": "Cap 100nF", "class": "capacitor.ceramic", "qty": 50, "pkg": "0603"}
    ]).encode("utf-8")
    resp = client.post(
        "/utilities/import",
        data={"import_file": (io.BytesIO(json_bytes), "parts.json")},
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert b"Imported 1 part(s)." in resp.data

    with app.app_context():
        types = [r["type"] for r in get_db().execute("SELECT type FROM partstest ORDER BY id").fetchall()]
        assert "10k Resistor" in types
        assert "Cap 100nF" in types

    # Orphaned datasheet scan and delete
    (data_dir / "unused.pdf").write_bytes(b"%PDF-unused")
    resp = client.post("/utilities/check-orphans")
    assert resp.status_code == 200
    assert b"unused.pdf" in resp.data
    assert b"ok.pdf" not in resp.data  # referenced by OpAmp

    # Attempting to delete a referenced file is skipped
    resp = client.post(
        "/utilities/delete-orphans",
        data={"filenames": ["ok.pdf", "unused.pdf"]},
        follow_redirects=True,
    )
    assert b"Deleted 1 orphaned file(s)" in resp.data
    assert (data_dir / "ok.pdf").exists()
    assert not (data_dir / "unused.pdf").exists()

    # Duplicate part button pre-fills /add?clone=<id>
    resp = client.get("/1/update")
    assert resp.status_code == 200
    assert b"/add?clone=1" in resp.data

    resp = client.get("/add?clone=1")
    assert resp.status_code == 200
    assert b"LM358" in resp.data
    assert b"Duplicating" in resp.data

    # Duplicate detection finds matching (manuf, partnum)
    with app.app_context():
        db = get_db()
        db.execute(
            "INSERT INTO partstest (type, class, qty, pkg, manuf, partnum, cost, location, description, notes, url) "
            "VALUES ('OpAmp Copy', 0, 5, 'DIP', 'ti', 'lm358', '0.50', 'B9', 'Duplicate', '', '')"
        )
        db.commit()

    resp = client.post("/utilities/check-duplicates")
    assert resp.status_code == 200
    assert b"1 duplicate group found." in resp.data
    assert b"OpAmp Copy" in resp.data
