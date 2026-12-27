# Partridge

<img src="partridge/static/images/partridge-icon.jpg" alt="Partridge logo" width="240">

A lightweight, Flask-based electronic parts inventory database.

Originally modeled on the [Flask tutorial](https://flask.palletsprojects.com/tutorial/) (`flaskr`), extended for managing electronic components, hierarchical categories, datasheets, and backups.

## Features

- **Dashboard Summary (`/`)** — Total part count, unique entries, total inventory value, out-of-stock count, largest category (linked to Browse), categories in use, datasheet coverage, SQLite database size, and uploaded datasheets folder size.
- **Browse & Search (`/browse`)** — Sortable/searchable table powered by DataTables with:
  - Inline **`−` / `+`** quantity buttons (updates immediately via AJAX).
  - **Duplicate** and **Edit** action icons on every row.
  - Collapsible **Batch Edit** bar (remembers collapsed state) to update category, location, quantity (set/add/subtract), package, manufacturer, cost, description, datasheet URL, notes, or delete multiple selected parts across pages.
- **Add, Edit & Duplicate Parts (`/add`, `/<id>/update`)** — Full part details including local datasheet file upload (`partridge/data/`) or external URL, one-click **Duplicate Part** pre-fill, and unsaved-changes warnings.
- **Category Editor (`/categories`)** — View and edit the hierarchical category tree in `partridge/static/class.xml` (add root/child categories, rename while preserving unique IDs, move/reparent with cycle protection, delete unused leaf categories, live filter, and clickable part-count badges linking to filtered Browse results).
- **Utilities (`/utilities`)**:
  - **Backup & Restore** — Download and safely restore `parts-db-YYYY-MM-DD.tar.gz` archives compatible with `backup.sh -u` (includes `tmp/parts.sqlite`, `tmp/data/`, and `tmp/class.xml`). Records the last backup timestamp and saves a `parts.sqlite.bak` safety copy before restoring.
  - **Export / Import** — Export parts as CSV or JSON (including resolved category paths) and import `.csv` or `.json` files with flexible header aliases and category matching.
  - **Orphaned Datasheets** — Scan `partridge/data/` for unreferenced files across all `parts*` tables and delete selected files safely.
  - **Duplicate Part Check** — Detect entries sharing the same manufacturer and non-empty part number (case-insensitive).
  - **Datasheet Deadlink Checker** — Verify local `/data/` files and external `http(s)` datasheet URLs in parallel.

## Install

```bash
git clone https://github.com/sharpk/parts-db
cd parts-db

python3 -m venv venv
. venv/bin/activate

pip install -e .
```

On Windows `cmd`:

```bat
py -3 -m venv venv
venv\Scripts\activate.bat
pip install -e .
```

## Run

Initialize the SQLite database (`instance/parts.sqlite`) and start the dev server:

```bash
export FLASK_APP=partridge
flask init-db
flask run --debug
```

(On older Flask 1.x/2.0 releases, use `export FLASK_ENV=development` before `flask run`.)

Open `http://127.0.0.1:5000` in a browser.

> **Note:** Each user has their own `parts<username>` table in SQLite. See the commented table definition in `partridge/schema.sql` for the expected column layout.

### Import SQL Data

To execute a `.sql` file formatted to match `partridge/schema.sql`:

```bash
flask import-db <sql-file>
```

### Running as a systemd Service

An example unit file is provided in `partridge.service`. Update `User`, `WorkingDirectory`, and `ExecStart` to match your installation before enabling it.

## Manual Backup & Helper Scripts

- **`backup.sh`** — Command-line backup and restore matching the Utilities page format (`tmp/parts.sqlite` and `tmp/data/`):
  ```bash
  ./backup.sh -p                    # create parts-db-YYYY-MM-DD.tar.gz
  ./backup.sh -u -f <backup.tar.gz> # unpack into instance/ and partridge/data/
  ```
- **`max-category-id.sh`** — Prints the highest numeric category ID currently in `partridge/static/class.xml`.

## Test

```bash
pip install '.[test]'
pytest
```

With coverage report:

```bash
coverage run -m pytest
coverage report
coverage html  # open htmlcov/index.html in a browser
```
