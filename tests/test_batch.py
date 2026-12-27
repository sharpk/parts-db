from partridge.db import get_db


def test_batch_update_and_delete(app, client, auth):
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
            "VALUES ('R1', 1, 10, '0805', 'Yageo', 'RC1', '0.01', 'A1', '10k', '', '')"
        )
        db.execute(
            "INSERT INTO partstest (type, class, qty, pkg, manuf, partnum, cost, location, description, notes, url) "
            "VALUES ('R2', 1, 2, '0805', 'Yageo', 'RC2', '0.01', 'A2', '1k', '', '')"
        )
        db.execute(
            "INSERT INTO partstest (type, class, qty, pkg, manuf, partnum, cost, location, description, notes, url) "
            "VALUES ('C1', 2, 5, '0603', 'Murata', 'GR1', '0.02', 'B1', '100nF', '', '')"
        )
        db.commit()

    # Browse page renders batch bar and checkboxes
    resp = client.get("/browse")
    assert resp.status_code == 200
    assert b"batch-update-form" in resp.data
    assert b"batch-row-cb" in resp.data

    # Update location, description, URL, and add quantity for parts 1 and 2
    resp = client.post(
        "/batch-update",
        data={
            "part_ids": "1,2",
            "apply_location": "1",
            "location": "Bin Z9",
            "apply_description": "1",
            "description": "Updated desc",
            "apply_url": "1",
            "url": "/data/shared.pdf",
            "apply_qty": "1",
            "qty_mode": "add",
            "qty_value": "5",
            # Unchecked field must NOT overwrite existing value
            "pkg": "1206",
        },
        follow_redirects=True,
    )
    assert b"Updated 2 part(s)" in resp.data

    with app.app_context():
        rows = {
            r["type"]: r
            for r in get_db().execute("SELECT * FROM partstest").fetchall()
        }
        assert rows["R1"]["location"] == "Bin Z9"
        assert rows["R2"]["location"] == "Bin Z9"
        assert rows["R1"]["description"] == "Updated desc"
        assert rows["R2"]["description"] == "Updated desc"
        assert rows["R1"]["url"] == "/data/shared.pdf"
        assert rows["R2"]["url"] == "/data/shared.pdf"
        assert rows["R1"]["qty"] == 15
        assert rows["R2"]["qty"] == 7
        assert rows["R1"]["pkg"] == "0805"  # untouched
        assert rows["C1"]["location"] == "B1"  # not selected

    # Subtract quantity clamps at 0
    client.post(
        "/batch-update",
        data={
            "part_ids": "2",
            "apply_qty": "1",
            "qty_mode": "sub",
            "qty_value": "50",
        },
        follow_redirects=True,
    )
    with app.app_context():
        r2 = get_db().execute("SELECT qty FROM partstest WHERE id = 2").fetchone()
        assert r2["qty"] == 0

    # Batch delete parts 1 and 2
    resp = client.post(
        "/batch-delete",
        data={"part_ids": "1,2"},
        follow_redirects=True,
    )
    assert b"Deleted 2 part(s)." in resp.data
    with app.app_context():
        remaining = get_db().execute("SELECT type FROM partstest").fetchall()
        assert [r["type"] for r in remaining] == ["C1"]

    # Quick +/- quantity endpoint on remaining part C1 (id=3, qty=5)
    resp = client.post("/3/adjust-qty", data={"delta": "2"})
    assert resp.status_code == 200
    assert resp.get_json() == {"id": 3, "qty": 7}

    resp = client.post("/3/adjust-qty", data={"delta": "-1"})
    assert resp.status_code == 200
    assert resp.get_json() == {"id": 3, "qty": 6}

    # Clamp at 0
    resp = client.post("/3/adjust-qty", data={"delta": "-99"})
    assert resp.status_code == 200
    assert resp.get_json() == {"id": 3, "qty": 0}

    # Invalid delta returns 400
    resp = client.post("/3/adjust-qty", data={"delta": "abc"})
    assert resp.status_code == 400
