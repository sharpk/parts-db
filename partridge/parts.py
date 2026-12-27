from flask import Blueprint
from flask import Response
from flask import after_this_request
from flask import flash
from flask import g
from flask import jsonify
from flask import redirect
from flask import render_template
from flask import request
from flask import send_file
from flask import url_for
from flask import current_app
from werkzeug.exceptions import abort

from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import date, datetime
import io
import json
import os
import shutil
import socket
import tarfile
import tempfile
import urllib.error
import urllib.parse
import urllib.request

from partridge.auth import login_required
from partridge.db import close_db, get_db

from partridge.classxml import (
    parse_hierarchy_xml,
    save_hierarchy_xml,
    get_class_string,
    get_linear_class_list,
    get_category_tree,
    add_category,
    rename_category,
    move_category,
    delete_category,
)


def _class_xml_path():
    return current_app.config["CLASS_XML"]


def _get_category_part_counts():
    """Return a dict mapping category id (int) -> number of parts for the current user."""
    counts = {}
    db = get_db()
    tablename = "parts" + g.user['username']
    try:
        rows = db.execute(
            "SELECT class, COUNT(*) AS cnt FROM " + tablename + " GROUP BY class"
        ).fetchall()
    except Exception:
        return counts
    for row in rows:
        try:
            counts[int(row['class'])] = row['cnt']
        except (TypeError, ValueError):
            continue
    return counts

bp = Blueprint("parts", __name__)

lastsearch = ''

def _format_bytes(num_bytes):
    """Format a byte count into a human-readable string."""
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024.0 or unit == "GB":
            return f"{int(size)} B" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024.0


@bp.route("/")
@login_required
def index():
    """Give the menu of choices"""
    # Gather summary statistics
    db = get_db()
    tablename = "parts"+g.user['username']
    parts = db.execute(
        "SELECT class, qty, cost, url FROM " + tablename,
    ).fetchall()
    parse_hierarchy_xml(_class_xml_path())
    class_list = get_linear_class_list()

    num = 0
    value = 0.0
    out_of_stock = 0
    with_datasheet = 0
    class_counts = {}
    for part in parts:
        qty = int(part['qty'])
        num += qty
        if qty == 0:
            out_of_stock += 1
        cost_str = (part['cost'] or '').strip()
        if cost_str:
            try:
                value += qty * float(cost_str)
            except ValueError:
                pass
        if (part['url'] or '').strip():
            with_datasheet += 1
        try:
            cid = str(part['class'])
            class_counts[cid] = class_counts.get(cid, 0) + 1
        except (TypeError, ValueError):
            pass

    largest_cat_name = None
    largest_cat_count = 0
    if class_counts:
        top_id, top_count = max(class_counts.items(), key=lambda kv: kv[1])
        largest_cat_name = get_class_string(top_id) or f"id #{top_id}"
        largest_cat_count = top_count

    db_path = current_app.config["DATABASE"]
    db_size = _format_bytes(os.path.getsize(db_path)) if os.path.isfile(db_path) else "N/A"

    data_dir = current_app.config["DATA_DIR"]
    data_files = 0
    data_bytes = 0
    if os.path.isdir(data_dir):
        for entry in os.scandir(data_dir):
            if entry.is_file():
                data_files += 1
                data_bytes += entry.stat().st_size

    unique_parts = len(parts)
    datasheet_pct = (100.0 * with_datasheet / unique_parts) if unique_parts else 0.0

    summary = {
        'total_num': str(num),
        'unique_parts': str(unique_parts),
        'total_value': '%.2f' % value,
        'out_of_stock': str(out_of_stock),
        'with_datasheet': str(with_datasheet),
        'datasheet_pct': '%.0f' % datasheet_pct,
        'categories_total': str(len(class_list)),
        'categories_used': str(len(class_counts)),
        'largest_cat_name': largest_cat_name,
        'largest_cat_count': str(largest_cat_count),
        'db_size': db_size,
        'data_files': str(data_files),
        'data_size': _format_bytes(data_bytes),
    }
    return render_template("parts/index.html", summary=summary)

@bp.route("/browse")
@login_required
def browse():
    """Show all the posts, most recent first."""
    if 'search' in request.args:
        searchstr = request.args['search']
    else:
        searchstr = lastsearch
    db = get_db()
    tablename = "parts"+g.user['username']
    parts = db.execute(
        "SELECT id, type, class, qty, pkg, manuf, partnum, cost, location, description, notes, url FROM " + tablename,
    ).fetchall()
    # parse the class xml file before get_class_string is called in the template
    parse_hierarchy_xml(_class_xml_path())
    class_list = get_linear_class_list()
    return render_template(
        "parts/browse.html",
        parts=parts,
        str_type=str,
        get_class_string=get_class_string,
        lastsearch=searchstr,
        class_list=class_list,
    )

def get_part(id):
    """Get a part by id.

    Checks that the id exists and optionally that the current user is
    the author.

    :param id: id of part to get
    :return: the part
    :raise 404: if a part with the given id doesn't exist
    """
    tablename = "parts"+g.user['username']
    part = (
        get_db()
        .execute(
            "SELECT id, type, class, qty, pkg, manuf, partnum, cost, location, description, notes, url"
            " FROM " + tablename + " WHERE id = ?",
            (id,),
        )
        .fetchone()
    )

    if part is None:
        abort(404, "Part id {0} doesn't exist.".format(id))

    return part


def _save_uploaded_datasheet(datafile, fallback_url):
    """Save an uploaded datasheet to DATA_DIR and return its URL (or fallback_url)."""
    if datafile and datafile.filename != '':
        src = os.path.join(current_app.config["UPLOAD_DIR"], datafile.filename)
        dest = os.path.join(current_app.config["DATA_DIR"], datafile.filename)
        try:
            datafile.save(src)
            shutil.move(src, dest)
            return url_for('send_datasheet', path=datafile.filename)
        except OSError:
            flash("File operation failed")
    return fallback_url


@bp.route("/add", methods=("GET", "POST"))
@login_required
def add():
    """Add a new part for the current user."""
    if request.method == "POST":
        ptype = request.form['type']
        manuf = request.form['manuf']
        partnum = request.form['partnum']
        pkg = request.form['pkg']
        description = request.form['description']
        pclass = request.form['class']
        qty = request.form['qty']
        location = request.form['location']
        cost = request.form['cost']
        notes = request.form['notes']
        url = request.form['url']
        datafile = request.files.get('datafile')
        error = None

        if not ptype:
            error = "Type is required."
        if not qty:
            error = "Quantity is required."

        if error is not None:
            flash(error)
        else:
            url = _save_uploaded_datasheet(datafile, url)
            db = get_db()
            tablename = "parts"+g.user['username']
            db.execute(
                "INSERT INTO " + tablename +" (type, class, qty, pkg, manuf, partnum, cost, location, description, notes, url) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (ptype, pclass, qty, pkg, manuf, partnum, cost, location, description, notes, url),
            )
            db.commit()
            flash("New part added to database.")
            return redirect(url_for("parts.browse"))

    prefill = None
    clone_raw = request.args.get("clone", "").strip()
    if clone_raw:
        try:
            prefill = get_part(int(clone_raw))
        except ValueError:
            flash("Invalid part ID to duplicate.")

    parse_hierarchy_xml(_class_xml_path())
    class_list = get_linear_class_list()
    return render_template("parts/add.html", class_list=class_list, prefill=prefill)


@bp.route("/<int:id>/update", methods=("GET", "POST"))
@login_required
def update(id):
    part = get_part(id)

    if request.method == "POST":
        ptype = request.form['type']
        manuf = request.form['manuf']
        partnum = request.form['partnum']
        pkg = request.form['pkg']
        description = request.form['description']
        pclass = request.form['class']
        qty = request.form['qty']
        location = request.form['location']
        cost = request.form['cost']
        notes = request.form['notes']
        url = request.form['url']
        datafile = request.files.get('datafile')
        error = None

        if not ptype:
            error = "Type is required."
        if not qty:
            error = "Quantity is required."

        if error is not None:
            flash(error)
        else:
            url = _save_uploaded_datasheet(datafile, url)
            db = get_db()
            tablename = "parts"+g.user['username']
            db.execute(
                "UPDATE " + tablename + " SET type = ?, class = ?, qty = ?, pkg = ?, manuf = ?, partnum = ?, cost = ?, location = ?, description = ?, notes = ?, url = ? WHERE id = ?", 
                (ptype, pclass, qty, pkg, manuf, partnum, cost, location, description, notes, url, id)
            )
            db.commit()
            return redirect(url_for("parts.browse"))

    parse_hierarchy_xml(_class_xml_path())
    class_list = get_linear_class_list()
    return render_template("parts/update.html", part=part, class_list=class_list)

@bp.route("/<int:id>/delete", methods=("POST",))
@login_required
def delete(id):
    """Delete a post.

    Ensures that the post exists and that the logged in user is the
    author of the post.
    """
    get_part(id)
    db = get_db()
    tablename = "parts"+g.user['username']
    db.execute("DELETE FROM " + tablename + " WHERE id = ?", (id,))
    db.commit()
    return redirect(url_for("parts.browse"))

@bp.route("/categories", methods=("GET",))
@login_required
def categories():
    """Display and edit the category hierarchy."""
    parse_hierarchy_xml(_class_xml_path())
    counts = _get_category_part_counts()
    tree = get_category_tree(counts=counts)
    class_list = get_linear_class_list()
    return render_template("parts/categories.html", tree=tree, class_list=class_list)


@bp.route("/categories/add", methods=("POST",))
@login_required
def category_add():
    """Add a new category to class.xml."""
    xml_path = _class_xml_path()
    name = request.form.get("name", "")
    parent_id = request.form.get("parent_id", "")
    try:
        parse_hierarchy_xml(xml_path)
        new_id = add_category(name, parent_id or None)
        save_hierarchy_xml(xml_path)
        flash(f'Added category "{name.strip()}" (id {new_id}).')
    except ValueError as exc:
        flash(str(exc))
    return redirect(url_for("parts.categories"))


@bp.route("/categories/<int:id>/rename", methods=("POST",))
@login_required
def category_rename(id):
    """Rename an existing category in class.xml."""
    xml_path = _class_xml_path()
    new_name = request.form.get("name", "")
    try:
        parse_hierarchy_xml(xml_path)
        rename_category(id, new_name)
        save_hierarchy_xml(xml_path)
        flash(f'Renamed category (id {id}) to "{new_name.strip()}".')
    except ValueError as exc:
        flash(str(exc))
    return redirect(url_for("parts.categories"))


@bp.route("/categories/<int:id>/move", methods=("POST",))
@login_required
def category_move(id):
    """Move an existing category to a different parent in class.xml."""
    xml_path = _class_xml_path()
    new_parent_id = request.form.get("parent_id", "")
    try:
        parse_hierarchy_xml(xml_path)
        move_category(id, new_parent_id or None)
        save_hierarchy_xml(xml_path)
        flash(f"Moved category (id {id}).")
    except ValueError as exc:
        flash(str(exc))
    return redirect(url_for("parts.categories"))


@bp.route("/categories/<int:id>/delete", methods=("POST",))
@login_required
def category_delete(id):
    """Delete an empty, unused category from class.xml."""
    xml_path = _class_xml_path()
    counts = _get_category_part_counts()
    if counts.get(id, 0) > 0:
        flash(
            f"Cannot delete category id {id}: {counts[id]} part(s) currently use it. "
            "Reassign those parts first."
        )
        return redirect(url_for("parts.categories"))
    try:
        parse_hierarchy_xml(xml_path)
        delete_category(id)
        save_hierarchy_xml(xml_path)
        flash(f"Deleted category (id {id}).")
    except ValueError as exc:
        flash(str(exc))
    return redirect(url_for("parts.categories"))


def _create_backup_archive(db_path, data_dir, xml_path=None):
    """Build a tar.gz backup matching backup.sh (tmp/parts.sqlite and tmp/data/)."""
    fd, tmp_path = tempfile.mkstemp(prefix="parts-db-backup-", suffix=".tar.gz")
    os.close(fd)
    try:
        with tarfile.open(tmp_path, "w:gz") as tar:
            if os.path.isfile(db_path):
                tar.add(db_path, arcname="tmp/parts.sqlite")
            # Always include tmp/data directory entry to match backup.sh -u checks
            if os.path.isdir(data_dir):
                tar.add(data_dir, arcname="tmp/data")
            else:
                info = tarfile.TarInfo(name="tmp/data")
                info.type = tarfile.DIRTYPE
                info.mode = 0o755
                tar.addfile(info)
            if xml_path and os.path.isfile(xml_path):
                tar.add(xml_path, arcname="tmp/class.xml")
        return tmp_path
    except Exception:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
        raise


def _check_datasheet_url(url, data_dir, timeout=8):
    """Check whether a local /data/ or external http(s) datasheet URL is reachable."""
    raw = (url or "").strip()
    if raw.startswith("/data/"):
        rel = urllib.parse.unquote(raw[len("/data/"):])
        real_base = os.path.realpath(data_dir)
        real_target = os.path.realpath(os.path.join(real_base, rel))
        try:
            in_dir = os.path.commonpath([real_base, real_target]) == real_base
        except ValueError:
            in_dir = False
        if in_dir and os.path.isfile(real_target):
            return {"ok": True, "status": "OK", "detail": "Local file exists"}
        return {"ok": False, "status": "MISSING", "detail": "Local file not found"}

    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return {"ok": False, "status": "INVALID", "detail": "Unsupported URL format"}

    headers = {
        "User-Agent": "Mozilla/5.0 (compatible; Partridge-Deadlink-Checker/1.0)"
    }

    def _request(method):
        req = urllib.request.Request(raw, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", resp.getcode())
            if method == "GET":
                resp.read(1)
            return status

    try:
        try:
            code = _request("HEAD")
        except urllib.error.HTTPError as head_err:
            if head_err.code in (400, 403, 405, 501):
                code = _request("GET")
            else:
                raise
        return {"ok": True, "status": "OK", "detail": f"HTTP {code}"}
    except urllib.error.HTTPError as err:
        return {"ok": False, "status": "BROKEN", "detail": f"HTTP {err.code} {err.reason}"}
    except (socket.timeout, TimeoutError):
        return {"ok": False, "status": "TIMEOUT", "detail": f"Timed out after {timeout}s"}
    except urllib.error.URLError as err:
        if isinstance(err.reason, (socket.timeout, TimeoutError)):
            return {"ok": False, "status": "TIMEOUT", "detail": f"Timed out after {timeout}s"}
        return {"ok": False, "status": "ERROR", "detail": str(err.reason)}
    except Exception as err:
        return {"ok": False, "status": "ERROR", "detail": str(err)}


def _get_parts_with_urls():
    """Return parts for the current user that have a non-empty datasheet URL."""
    db = get_db()
    tablename = "parts" + g.user['username']
    return db.execute(
        "SELECT id, type, manuf, partnum, url FROM " + tablename +
        " WHERE url IS NOT NULL AND TRIM(url) != ''"
    ).fetchall()


def _get_referenced_datasheet_filenames():
    """Return a set of filenames referenced by /data/... URLs across all parts* tables."""
    referenced = set()
    db = get_db()
    tables = db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'parts%'"
    ).fetchall()
    for tbl in tables:
        table_name = tbl["name"]
        try:
            rows = db.execute(
                f'SELECT url FROM "{table_name}" WHERE url IS NOT NULL AND TRIM(url) != \'\''
            ).fetchall()
        except Exception:
            continue
        for row in rows:
            raw = (row["url"] or "").strip()
            if raw.startswith("/data/"):
                rel = urllib.parse.unquote(raw[len("/data/"):]).split("?", 1)[0].split("#", 1)[0]
                if rel:
                    referenced.add(os.path.normpath(rel))
    return referenced


def _find_orphaned_datasheets(data_dir):
    """Return list of orphaned file dicts inside data_dir not referenced by any part."""
    referenced = _get_referenced_datasheet_filenames()
    orphans = []
    if not os.path.isdir(data_dir):
        return orphans
    for entry in os.scandir(data_dir):
        if not entry.is_file():
            continue
        name = entry.name
        if os.path.normpath(name) in referenced:
            continue
        st = entry.stat()
        orphans.append({
            "name": name,
            "size_bytes": st.st_size,
            "size": _format_bytes(st.st_size),
            "mtime": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M"),
            "url": url_for("send_datasheet", path=name),
        })
    orphans.sort(key=lambda o: o["name"].lower())
    return orphans


def _find_duplicate_parts():
    """Find groups of parts sharing the same non-empty (manuf, partnum)."""
    db = get_db()
    tablename = "parts" + g.user['username']
    rows = db.execute(
        f"SELECT id, type, manuf, partnum, qty, pkg, location FROM {tablename} "
        "WHERE partnum IS NOT NULL AND TRIM(partnum) != ''"
    ).fetchall()

    groups = {}
    for row in rows:
        manuf_key = (row["manuf"] or "").strip().lower()
        partnum_key = (row["partnum"] or "").strip().lower()
        key = (manuf_key, partnum_key)
        groups.setdefault(key, []).append({
            "id": row["id"],
            "type": row["type"],
            "manuf": (row["manuf"] or "").strip(),
            "partnum": (row["partnum"] or "").strip(),
            "qty": row["qty"],
            "pkg": row["pkg"],
            "location": row["location"],
        })

    duplicates = []
    for (_m, _p), items in groups.items():
        if len(items) > 1:
            items.sort(key=lambda r: r["id"])
            duplicates.append({
                "manuf": items[0]["manuf"],
                "partnum": items[0]["partnum"],
                "items": items,
            })
    duplicates.sort(key=lambda g: (g["manuf"].lower(), g["partnum"].lower()))
    return duplicates


def _last_backup_marker_path():
    return os.path.join(current_app.instance_path, "last_backup.txt")


def _get_last_backup_timestamp():
    marker = _last_backup_marker_path()
    try:
        if os.path.isfile(marker):
            with open(marker, "r", encoding="utf-8") as f:
                val = f.read().strip()
                return val or None
    except OSError:
        pass
    return None


def _record_last_backup_timestamp():
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        os.makedirs(current_app.instance_path, exist_ok=True)
        with open(_last_backup_marker_path(), "w", encoding="utf-8") as f:
            f.write(stamp + "\n")
    except OSError:
        pass
    return stamp


def _restore_backup_archive(archive_path, db_path, data_dir, xml_path=None):
    """Validate and restore a backup.sh-compatible tar.gz archive safely."""
    with tarfile.open(archive_path, "r:gz") as tar:
        members = tar.getmembers()
        sqlite_member = None
        xml_member = None
        data_members = []

        for m in members:
            # Reject symlinks, hardlinks, device nodes, absolute paths, and '..'
            if m.issym() or m.islnk() or not (m.isfile() or m.isdir()):
                raise ValueError(f"Unsupported archive entry: {m.name}")
            norm = os.path.normpath(m.name)
            if norm.startswith("/") or norm == ".." or norm.startswith(".." + os.sep):
                raise ValueError(f"Unsafe path in archive: {m.name}")

            if norm == os.path.join("tmp", "parts.sqlite") and m.isfile():
                sqlite_member = m
            elif norm == os.path.join("tmp", "class.xml") and m.isfile():
                xml_member = m
            elif norm.startswith(os.path.join("tmp", "data") + os.sep) and m.isfile():
                rel = norm[len(os.path.join("tmp", "data") + os.sep):]
                if rel:
                    data_members.append((m, rel))

        if sqlite_member is None:
            raise ValueError("Archive is missing tmp/parts.sqlite.")

        # Validate SQLite header magic bytes before touching live files
        extracted_db = tar.extractfile(sqlite_member)
        if extracted_db is None:
            raise ValueError("Could not read tmp/parts.sqlite from archive.")
        db_bytes = extracted_db.read()
        if not db_bytes.startswith(b"SQLite format 3\x00"):
            raise ValueError("tmp/parts.sqlite is not a valid SQLite database file.")

        # Safety backup of existing database before overwriting
        close_db()
        if os.path.isfile(db_path):
            shutil.copy2(db_path, db_path + ".bak")

        os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
        with open(db_path, "wb") as f:
            f.write(db_bytes)

        os.makedirs(data_dir, exist_ok=True)
        real_data_dir = os.path.realpath(data_dir)
        restored_files = 0
        for member, rel in data_members:
            target = os.path.realpath(os.path.join(real_data_dir, rel))
            if os.path.commonpath([real_data_dir, target]) != real_data_dir:
                raise ValueError(f"Unsafe data path in archive: {member.name}")
            os.makedirs(os.path.dirname(target), exist_ok=True)
            src_f = tar.extractfile(member)
            if src_f is not None:
                with open(target, "wb") as out_f:
                    shutil.copyfileobj(src_f, out_f)
                restored_files += 1

        restored_xml = False
        if xml_member is not None and xml_path:
            src_xml = tar.extractfile(xml_member)
            if src_xml is not None:
                xml_bytes = src_xml.read()
                os.makedirs(os.path.dirname(os.path.abspath(xml_path)), exist_ok=True)
                with open(xml_path, "wb") as out_xml:
                    out_xml.write(xml_bytes)
                restored_xml = True

    return {"data_files": restored_files, "restored_xml": restored_xml}


def _render_utilities(results=None, summary=None, orphans=None, orphan_summary=None, duplicates=None):
    url_count = len(_get_parts_with_urls())
    return render_template(
        "parts/utilities.html",
        url_count=url_count,
        last_backup=_get_last_backup_timestamp(),
        results=results,
        summary=summary,
        orphans=orphans,
        orphan_summary=orphan_summary,
        duplicates=duplicates,
    )


@bp.route("/utilities", methods=("GET",))
@login_required
def utilities():
    """Show database utilities page."""
    return _render_utilities()


@bp.route("/utilities/check-duplicates", methods=("POST",))
@login_required
def utilities_check_duplicates():
    """Scan current user's parts for duplicate (manuf, partnum) entries."""
    duplicates = _find_duplicate_parts()
    return _render_utilities(duplicates=duplicates)


@bp.route("/utilities/check-orphans", methods=("POST",))
@login_required
def utilities_check_orphans():
    """Scan DATA_DIR for files not referenced by any part's /data/ URL."""
    data_dir = current_app.config["DATA_DIR"]
    orphans = _find_orphaned_datasheets(data_dir)
    total_bytes = sum(o["size_bytes"] for o in orphans)
    orphan_summary = {
        "count": len(orphans),
        "total_size": _format_bytes(total_bytes),
    }
    return _render_utilities(orphans=orphans, orphan_summary=orphan_summary)


@bp.route("/utilities/delete-orphans", methods=("POST",))
@login_required
def utilities_delete_orphans():
    """Delete selected orphaned datasheet files after re-checking references."""
    data_dir = current_app.config["DATA_DIR"]
    real_base = os.path.realpath(data_dir)
    selected = request.form.getlist("filenames")
    if not selected:
        flash("No files selected for deletion.")
        return redirect(url_for("parts.utilities"))

    referenced = _get_referenced_datasheet_filenames()
    deleted = 0
    skipped = 0
    freed_bytes = 0
    for name in selected:
        if not name or os.path.basename(name) != name:
            skipped += 1
            continue
        if os.path.normpath(name) in referenced:
            skipped += 1
            continue
        real_target = os.path.realpath(os.path.join(real_base, name))
        try:
            in_dir = os.path.commonpath([real_base, real_target]) == real_base
        except ValueError:
            in_dir = False
        if not in_dir or not os.path.isfile(real_target):
            skipped += 1
            continue
        try:
            freed_bytes += os.path.getsize(real_target)
            os.unlink(real_target)
            deleted += 1
        except OSError:
            skipped += 1

    msg = f"Deleted {deleted} orphaned file(s) ({_format_bytes(freed_bytes)} freed)"
    if skipped:
        msg += f" ({skipped} skipped)"
    flash(msg + ".")
    return redirect(url_for("parts.utilities"))


@bp.route("/utilities/backup", methods=("POST",))
@login_required
def utilities_backup():
    """Create and download a tar.gz backup matching backup.sh format."""
    db_path = current_app.config["DATABASE"]
    data_dir = current_app.config["DATA_DIR"]
    xml_path = _class_xml_path()
    backup_name = f"parts-db-{date.today().isoformat()}.tar.gz"
    tmp_path = _create_backup_archive(db_path, data_dir, xml_path)
    _record_last_backup_timestamp()

    @after_this_request
    def _cleanup(response):
        try:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
        except OSError:
            pass
        return response

    response = send_file(tmp_path, mimetype="application/gzip", as_attachment=True)
    response.headers["Content-Disposition"] = f'attachment; filename="{backup_name}"'
    return response


@bp.route("/utilities/restore", methods=("POST",))
@login_required
def utilities_restore():
    """Validate and restore a backup tar.gz archive."""
    upload = request.files.get("backup_file")
    if not upload or not upload.filename:
        flash("Please choose a .tar.gz backup file to restore.")
        return redirect(url_for("parts.utilities"))

    lower_name = upload.filename.lower()
    if not (lower_name.endswith(".tar.gz") or lower_name.endswith(".tgz")):
        flash("Backup file must be a .tar.gz or .tgz archive.")
        return redirect(url_for("parts.utilities"))

    fd, tmp_archive = tempfile.mkstemp(prefix="parts-db-restore-", suffix=".tar.gz")
    os.close(fd)
    try:
        upload.save(tmp_archive)
        info = _restore_backup_archive(
            tmp_archive,
            current_app.config["DATABASE"],
            current_app.config["DATA_DIR"],
            _class_xml_path(),
        )
        msg = f"Restore complete: database and {info['data_files']} datasheet file(s) restored"
        if info["restored_xml"]:
            msg += " (including class.xml)"
        flash(msg + ". Previous database saved as parts.sqlite.bak.")
    except (ValueError, tarfile.TarError, OSError) as exc:
        flash(f"Restore failed: {exc}")
    finally:
        if os.path.exists(tmp_archive):
            os.unlink(tmp_archive)

    return redirect(url_for("parts.utilities"))


@bp.route("/utilities/check-links", methods=("POST",))
@login_required
def utilities_check_links():
    """Check all datasheet URLs for the current user and render results."""
    parts = _get_parts_with_urls()
    data_dir = current_app.config["DATA_DIR"]
    url_count = len(parts)

    # Deduplicate checks so identical URLs are only requested once
    unique_urls = sorted({row["url"].strip() for row in parts})
    url_statuses = {}
    if unique_urls:
        max_workers = min(8, len(unique_urls))
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            future_map = {
                url: executor.submit(_check_datasheet_url, url, data_dir)
                for url in unique_urls
            }
            for url, future in future_map.items():
                url_statuses[url] = future.result()

    results = []
    ok_count = 0
    broken_count = 0
    for row in parts:
        clean_url = row["url"].strip()
        check = url_statuses[clean_url]
        if check["ok"]:
            ok_count += 1
        else:
            broken_count += 1
        results.append({
            "id": row["id"],
            "type": row["type"],
            "manuf": row["manuf"],
            "partnum": row["partnum"],
            "url": clean_url,
            "ok": check["ok"],
            "status": check["status"],
            "detail": check["detail"],
        })

    # Show broken/missing/error links first
    results.sort(key=lambda r: (r["ok"], r["status"], r["type"].lower()))
    summary = {
        "total": url_count,
        "ok": ok_count,
        "broken": broken_count,
    }
    return _render_utilities(results=results, summary=summary)


_EXPORT_COLUMNS = (
    "type",
    "class_id",
    "class",
    "qty",
    "pkg",
    "manuf",
    "partnum",
    "cost",
    "location",
    "description",
    "notes",
    "url",
)

_IMPORT_COLUMN_ALIASES = {
    "type": "type",
    "name": "type",
    "part": "type",
    "part name": "type",
    "class_id": "class_id",
    "class id": "class_id",
    "category_id": "class_id",
    "class": "class",
    "category": "class",
    "classification": "class",
    "qty": "qty",
    "quantity": "qty",
    "count": "qty",
    "pkg": "pkg",
    "package": "pkg",
    "footprint": "pkg",
    "manuf": "manuf",
    "manufacturer": "manuf",
    "mfg": "manuf",
    "partnum": "partnum",
    "part_num": "partnum",
    "part number": "partnum",
    "manufacturer part number": "partnum",
    "mpn": "partnum",
    "cost": "cost",
    "price": "cost",
    "unit price": "cost",
    "unit_price": "cost",
    "location": "location",
    "bin": "location",
    "storage": "location",
    "description": "description",
    "desc": "description",
    "notes": "notes",
    "note": "notes",
    "url": "url",
    "datasheet": "url",
    "datasheet url": "url",
    "datasheet_url": "url",
}


def _normalize_import_row(raw_row, class_by_id, class_by_path, unique_class_by_leaf):
    """Map an imported CSV/JSON dict to a parts table tuple, or None if invalid."""
    if not isinstance(raw_row, dict):
        return None

    mapped = {}
    for key, val in raw_row.items():
        if key is None:
            continue
        norm_key = _IMPORT_COLUMN_ALIASES.get(str(key).strip().lower())
        if norm_key is None or norm_key in mapped:
            continue
        mapped[norm_key] = "" if val is None else str(val).strip()

    ptype = mapped.get("type", "")
    if not ptype:
        return None

    raw_qty = mapped.get("qty", "")
    if raw_qty == "":
        return None
    try:
        qty = int(float(raw_qty))
    except ValueError:
        return None

    # Resolve category id: explicit class_id -> full path -> unique leaf name -> -1
    class_id = -1
    raw_cid = mapped.get("class_id", "")
    if raw_cid != "":
        try:
            cid_int = int(raw_cid)
            if cid_int in class_by_id:
                class_id = cid_int
        except ValueError:
            pass
    if class_id == -1:
        raw_class = mapped.get("class", "").lower()
        if raw_class in class_by_path:
            class_id = class_by_path[raw_class]
        elif raw_class in unique_class_by_leaf:
            class_id = unique_class_by_leaf[raw_class]

    return (
        ptype,
        class_id,
        qty,
        mapped.get("pkg", ""),
        mapped.get("manuf", ""),
        mapped.get("partnum", ""),
        mapped.get("cost", "").lstrip("$").strip(),
        mapped.get("location", ""),
        mapped.get("description", ""),
        mapped.get("notes", ""),
        mapped.get("url", ""),
    )


def _build_class_lookup(class_list):
    """Return (by_id, by_path_lower, unique_by_leaf_lower) lookup dicts."""
    by_id = {}
    by_path = {}
    leaf_counts = {}
    leaf_ids = {}
    for cid, path in class_list:
        by_id[cid] = path
        by_path[path.lower()] = cid
        leaf = path.split(".")[-1].lower()
        leaf_counts[leaf] = leaf_counts.get(leaf, 0) + 1
        leaf_ids[leaf] = cid
    unique_leaf = {leaf: cid for leaf, cid in leaf_ids.items() if leaf_counts[leaf] == 1}
    return by_id, by_path, unique_leaf


@bp.route("/utilities/export", methods=("GET",))
@login_required
def utilities_export():
    """Export all parts for the current user as CSV or JSON."""
    fmt = request.args.get("format", "csv").strip().lower()
    if fmt not in ("csv", "json"):
        flash("Unsupported export format.")
        return redirect(url_for("parts.utilities"))

    db = get_db()
    tablename = "parts" + g.user['username']
    rows = db.execute(
        "SELECT type, class, qty, pkg, manuf, partnum, cost, location, description, notes, url "
        "FROM " + tablename
    ).fetchall()

    parse_hierarchy_xml(_class_xml_path())
    export_rows = []
    for row in rows:
        export_rows.append({
            "type": row["type"],
            "class_id": row["class"],
            "class": get_class_string(str(row["class"])),
            "qty": row["qty"],
            "pkg": row["pkg"],
            "manuf": row["manuf"],
            "partnum": row["partnum"],
            "cost": row["cost"],
            "location": row["location"],
            "description": row["description"],
            "notes": row["notes"],
            "url": row["url"],
        })

    stamp = date.today().isoformat()
    if fmt == "json":
        payload = json.dumps(export_rows, indent=2)
        return Response(
            payload,
            mimetype="application/json",
            headers={
                "Content-Disposition": f'attachment; filename="parts-db-{stamp}.json"'
            },
        )

    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=_EXPORT_COLUMNS)
    writer.writeheader()
    writer.writerows(export_rows)
    return Response(
        buf.getvalue(),
        mimetype="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="parts-db-{stamp}.csv"'
        },
    )


@bp.route("/utilities/import", methods=("POST",))
@login_required
def utilities_import():
    """Import parts from an uploaded CSV or JSON file."""
    upload = request.files.get("import_file")
    if not upload or not upload.filename:
        flash("Please choose a CSV or JSON file to import.")
        return redirect(url_for("parts.utilities"))

    filename = upload.filename.lower()
    try:
        text = upload.read().decode("utf-8-sig")
    except UnicodeDecodeError:
        flash("Could not read file as UTF-8 text.")
        return redirect(url_for("parts.utilities"))

    if filename.endswith(".json"):
        try:
            raw_items = json.loads(text)
        except json.JSONDecodeError as exc:
            flash(f"Invalid JSON file: {exc}")
            return redirect(url_for("parts.utilities"))
        if not isinstance(raw_items, list):
            flash("JSON file must contain an array of part objects.")
            return redirect(url_for("parts.utilities"))
    elif filename.endswith(".csv"):
        reader = csv.DictReader(io.StringIO(text))
        if not reader.fieldnames:
            flash("CSV file is empty or missing a header row.")
            return redirect(url_for("parts.utilities"))
        raw_items = list(reader)
    else:
        flash("Unsupported file type. Please upload a .csv or .json file.")
        return redirect(url_for("parts.utilities"))

    parse_hierarchy_xml(_class_xml_path())
    by_id, by_path, unique_leaf = _build_class_lookup(get_linear_class_list())

    to_insert = []
    skipped = 0
    for item in raw_items:
        parsed = _normalize_import_row(item, by_id, by_path, unique_leaf)
        if parsed is None:
            skipped += 1
        else:
            to_insert.append(parsed)

    if not to_insert:
        flash("No valid parts found to import (each row needs a name/type and whole-number qty).")
        return redirect(url_for("parts.utilities"))

    db = get_db()
    tablename = "parts" + g.user['username']
    db.executemany(
        "INSERT INTO " + tablename +
        " (type, class, qty, pkg, manuf, partnum, cost, location, description, notes, url)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        to_insert,
    )
    db.commit()

    msg = f"Imported {len(to_insert)} part(s)"
    if skipped:
        msg += f" ({skipped} row(s) skipped)"
    flash(msg + ".")
    return redirect(url_for("parts.utilities"))


_BATCH_ALLOWED_TEXT_FIELDS = ("location", "pkg", "manuf", "cost", "description", "url", "notes")


def _parse_batch_part_ids(form):
    """Parse and deduplicate integer part IDs submitted by a batch form."""
    ids = []
    seen = set()
    for raw in form.getlist("part_ids"):
        for piece in str(raw).split(","):
            piece = piece.strip()
            if not piece:
                continue
            cid = int(piece)
            if cid not in seen:
                seen.add(cid)
                ids.append(cid)
    return ids


@bp.route("/batch-update", methods=("POST",))
@login_required
def batch_update():
    """Update selected fields across multiple parts in a single transaction."""
    try:
        part_ids = _parse_batch_part_ids(request.form)
    except ValueError:
        flash("Invalid part selection.")
        return redirect(url_for("parts.browse"))

    if not part_ids:
        flash("No parts selected.")
        return redirect(url_for("parts.browse"))

    set_clauses = []
    params = []
    updated_labels = []

    if request.form.get("apply_class"):
        raw_class = request.form.get("class", "").strip()
        try:
            class_id = int(raw_class)
        except ValueError:
            flash("Invalid category selected.")
            return redirect(url_for("parts.browse"))
        set_clauses.append("class = ?")
        params.append(class_id)
        updated_labels.append("category")

    for field in _BATCH_ALLOWED_TEXT_FIELDS:
        if request.form.get(f"apply_{field}"):
            set_clauses.append(f"{field} = ?")
            params.append(request.form.get(field, ""))
            updated_labels.append(field)

    if request.form.get("apply_qty"):
        qty_mode = request.form.get("qty_mode", "set")
        raw_qty = request.form.get("qty_value", "").strip()
        try:
            qty_val = int(raw_qty)
        except ValueError:
            flash("Quantity must be a whole number.")
            return redirect(url_for("parts.browse"))
        if qty_mode == "add":
            set_clauses.append("qty = qty + ?")
            params.append(qty_val)
            updated_labels.append(f"qty (+{qty_val})")
        elif qty_mode == "sub":
            set_clauses.append("qty = MAX(0, qty - ?)")
            params.append(qty_val)
            updated_labels.append(f"qty (-{qty_val})")
        else:
            set_clauses.append("qty = ?")
            params.append(qty_val)
            updated_labels.append(f"qty (={qty_val})")

    if not set_clauses:
        flash("Select at least one field to update.")
        return redirect(url_for("parts.browse"))

    placeholders = ",".join("?" for _ in part_ids)
    db = get_db()
    tablename = "parts" + g.user['username']
    cur = db.execute(
        f"UPDATE {tablename} SET {', '.join(set_clauses)} WHERE id IN ({placeholders})",
        params + part_ids,
    )
    db.commit()
    flash(f"Updated {cur.rowcount} part(s): {', '.join(updated_labels)}.")
    return redirect(url_for("parts.browse"))


@bp.route("/batch-delete", methods=("POST",))
@login_required
def batch_delete():
    """Delete multiple selected parts in a single transaction."""
    try:
        part_ids = _parse_batch_part_ids(request.form)
    except ValueError:
        flash("Invalid part selection.")
        return redirect(url_for("parts.browse"))

    if not part_ids:
        flash("No parts selected.")
        return redirect(url_for("parts.browse"))

    placeholders = ",".join("?" for _ in part_ids)
    db = get_db()
    tablename = "parts" + g.user['username']
    cur = db.execute(
        f"DELETE FROM {tablename} WHERE id IN ({placeholders})",
        part_ids,
    )
    db.commit()
    flash(f"Deleted {cur.rowcount} part(s).")
    return redirect(url_for("parts.browse"))


@bp.route("/<int:id>/adjust-qty", methods=("POST",))
@login_required
def adjust_qty(id):
    """Adjust a single part's quantity by an integer delta and return JSON."""
    get_part(id)
    raw_delta = request.form.get("delta")
    if raw_delta is None and request.is_json:
        raw_delta = (request.get_json(silent=True) or {}).get("delta")
    try:
        delta = int(raw_delta)
    except (TypeError, ValueError):
        return jsonify({"error": "Invalid quantity delta."}), 400

    db = get_db()
    tablename = "parts" + g.user['username']
    db.execute(
        f"UPDATE {tablename} SET qty = MAX(0, qty + ?) WHERE id = ?",
        (delta, id),
    )
    db.commit()
    row = db.execute(f"SELECT qty FROM {tablename} WHERE id = ?", (id,)).fetchone()
    return jsonify({"id": id, "qty": row["qty"]})


@bp.route('/search/<search_str>', methods = ['GET'])
def post_search(search_str):
    global lastsearch
    lastsearch = search_str
    print("post_search: received " + search_str)
    return lastsearch
