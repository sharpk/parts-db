import os
import shutil
import tempfile

import pytest

from partridge import classxml
from partridge.db import get_db


SAMPLE_XML = """<hierarchy>
  <child name="connector" id="0">
    <child name="pin" id="22"/>
  </child>
  <child name="resistor" id="1">
    <child name="power" id="32"/>
  </child>
</hierarchy>
"""


def _write_temp_xml(tmp_path, content=SAMPLE_XML):
    xml_path = tmp_path / "class.xml"
    xml_path.write_text(content, encoding="utf-8")
    return str(xml_path)


def test_classxml_add_rename_move_delete(tmp_path):
    xml_path = _write_temp_xml(tmp_path)
    classxml.parse_hierarchy_xml(xml_path)

    assert classxml.get_next_class_id() == 33

    # Add root category
    sensor_id = classxml.add_category("sensor")
    assert sensor_id == "33"
    assert classxml.get_class_string(sensor_id) == "sensor"

    # Add child category
    temp_id = classxml.add_category("temperature", sensor_id)
    assert temp_id == "34"
    assert classxml.get_class_string(temp_id) == "sensor.temperature"

    # Rename preserves id
    classxml.rename_category(temp_id, "thermal")
    assert classxml.get_class_string(temp_id) == "sensor.thermal"

    # Prevent moving a node into itself or its descendant
    with pytest.raises(ValueError):
        classxml.move_category(sensor_id, sensor_id)
    with pytest.raises(ValueError):
        classxml.move_category(sensor_id, temp_id)

    # Move child to root
    classxml.move_category(temp_id, None)
    assert classxml.get_class_string(temp_id) == "thermal"

    # Move into another category
    classxml.move_category(temp_id, "1")
    assert classxml.get_class_string(temp_id) == "resistor.thermal"

    # Cannot delete parent with children
    with pytest.raises(ValueError):
        classxml.delete_category("1")

    # Delete leaf
    classxml.delete_category(temp_id)
    assert classxml.find_child_by_id(temp_id) is None

    # Save and reload round-trip
    classxml.save_hierarchy_xml(xml_path)
    classxml.parse_hierarchy_xml(xml_path)
    assert classxml.get_class_string(sensor_id) == "sensor"
    assert classxml.get_class_string("22") == "connector.pin"


def test_categories_routes(app, client, auth, tmp_path):
    xml_path = _write_temp_xml(tmp_path)
    app.config["CLASS_XML"] = xml_path

    # Unauthenticated redirects to login
    assert client.get("/categories").status_code == 302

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
            "VALUES ('R1', 32, 10, 'TH', '', '', '0.10', 'A1', 'Power resistor', '', '')"
        )
        db.commit()

    resp = client.get("/categories")
    assert resp.status_code == 200
    assert b"connector" in resp.data
    assert b"1 part" in resp.data
    assert b'href="/browse?search=resistor.power"' in resp.data

    # Add
    resp = client.post("/categories/add", data={"name": "capacitor", "parent_id": ""}, follow_redirects=True)
    assert b'Added category "capacitor" (id 33).' in resp.data

    # Rename
    resp = client.post("/categories/33/rename", data={"name": "cap"}, follow_redirects=True)
    assert b'Renamed category (id 33) to "cap".' in resp.data

    # Move under resistor
    resp = client.post("/categories/33/move", data={"parent_id": "1"}, follow_redirects=True)
    assert b"Moved category (id 33)." in resp.data

    # Block delete when used by a part
    resp = client.post("/categories/32/delete", follow_redirects=True)
    assert b"Cannot delete category id 32" in resp.data

    # Block delete when category has children
    resp = client.post("/categories/1/delete", follow_redirects=True)
    assert b"Cannot delete a category that has subcategories" in resp.data

    # Delete unused leaf
    resp = client.post("/categories/33/delete", follow_redirects=True)
    assert b"Deleted category (id 33)." in resp.data

    # Verify XML was updated
    classxml.parse_hierarchy_xml(xml_path)
    assert classxml.find_child_by_id("33") is None
