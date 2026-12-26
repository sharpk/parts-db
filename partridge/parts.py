from flask import Blueprint
from flask import flash
from flask import g
from flask import redirect
from flask import render_template
from flask import request
from flask import url_for
from flask import current_app
from werkzeug.exceptions import abort

import os
import shutil

from partridge.auth import login_required
from partridge.db import get_db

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

@bp.route("/")
@login_required
def index():
    """Give the menu of choices"""
    # Gather summary statistics
    db = get_db()
    tablename = "parts"+g.user['username']
    parts = db.execute(
        "SELECT qty, cost FROM " + tablename,
    ).fetchall()
    summary = dict()
    num = 0
    value = 0.0
    for part in parts:
        num = num + int(part['qty'])
        if len(part['cost']) > 0:
            value = value + (part['qty'] * float(part['cost']))
    summary['total_num'] = str(num)
    summary['total_value'] = '%.2f' % value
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
    return render_template("parts/browse.html", parts=parts, str_type=str, get_class_string=get_class_string, lastsearch=searchstr)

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

    parse_hierarchy_xml(_class_xml_path())
    class_list = get_linear_class_list()
    return render_template("parts/add.html", class_list=class_list)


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


@bp.route('/search/<search_str>', methods = ['GET'])
def post_search(search_str):
    global lastsearch
    lastsearch = search_str
    print("post_search: received " + search_str)
    return lastsearch
