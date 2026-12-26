import os
import tempfile
import xml.etree.ElementTree as ET

root = None


def parse_hierarchy_xml(xml_file):
	global root
	tree = ET.parse(xml_file)
	root = tree.getroot()


def _indent_xml(elem, level=0):
	indent = "\n" + level * "  "
	if len(elem):
		if not elem.text or not elem.text.strip():
			elem.text = indent + "  "
		if not elem.tail or not elem.tail.strip():
			elem.tail = indent
		for child in elem:
			_indent_xml(child, level + 1)
		if not child.tail or not child.tail.strip():
			child.tail = indent
	else:
		if level and (not elem.tail or not elem.tail.strip()):
			elem.tail = indent


def save_hierarchy_xml(xml_file):
	if root is None:
		raise ValueError("No hierarchy loaded.")
	_indent_xml(root)
	tree = ET.ElementTree(root)
	target_dir = os.path.dirname(os.path.abspath(xml_file))
	fd, tmp_path = tempfile.mkstemp(prefix=".class_", suffix=".xml", dir=target_dir)
	try:
		with os.fdopen(fd, "wb") as f:
			tree.write(f, encoding="utf-8", xml_declaration=False)
			f.write(b"\n")
		os.replace(tmp_path, xml_file)
	except Exception:
		if os.path.exists(tmp_path):
			os.unlink(tmp_path)
		raise


def find_child_by_id(id):
	if root is None:
		return None
	target = str(id)
	for child in root.iter('child'):
		if child.attrib['id'] == target:
			return child
	return None


def find_parent_of(node):
	if root is None or node is None:
		return None
	for parent in root.iter():
		for child in parent:
			if child is node:
				return parent
	return None


def get_next_class_id():
	if root is None:
		return 0
	max_id = -1
	for child in root.iter('child'):
		try:
			cid = int(child.attrib['id'])
			if cid > max_id:
				max_id = cid
		except (ValueError, KeyError):
			continue
	return max_id + 1


# get string of class names starting from root to given id
def get_class_string(id):
	delimiter = '.'
	name_list = list()
	class_iter = find_child_by_id(id)
	while class_iter is not None and class_iter.tag == 'child':
		name_list.append(class_iter.attrib['name'])
		class_iter = find_parent_of(class_iter)
	name_list.reverse()
	return_str = ""
	for name in name_list:
		return_str = return_str + delimiter + name
	return return_str[1:]


# get list of child id values for given id (includes id itself)
def get_class_children(id):
	id_list = list()

	start_class = find_child_by_id(id)
	if start_class is not None:
		for child in start_class.iter('child'):
			id_list.append(child.attrib['id'])
	return id_list


# get a sorted list of tuples which contains the id followed by the
# class string. Sorted by the class string
def get_linear_class_list():
	d = dict()
	for child in root.iter('child'):
		d[int(child.attrib['id'])] = get_class_string(child.attrib['id'])
	return sorted(d.items(), key=lambda kv: kv[1])


def get_category_tree(counts=None):
	"""Return nested list of category dicts for rendering the hierarchy tree."""
	if root is None:
		return []
	counts = counts or {}

	def _build(node, prefix=""):
		items = []
		for child in node:
			if child.tag != 'child':
				continue
			cid = child.attrib['id']
			name = child.attrib['name']
			path = f"{prefix}.{name}" if prefix else name
			children = _build(child, path)
			direct_count = counts.get(int(cid), 0) if cid.isdigit() else 0
			total_count = direct_count + sum(c['total_count'] for c in children)
			items.append({
				'id': cid,
				'name': name,
				'path': path,
				'direct_count': direct_count,
				'total_count': total_count,
				'children': children,
			})
		return items

	return _build(root)


def add_category(name, parent_id=None):
	"""Add a new category under parent_id (or root if None/empty). Returns new id string."""
	name = (name or "").strip()
	if not name:
		raise ValueError("Category name is required.")

	if parent_id is None or str(parent_id).strip() == "":
		parent = root
	else:
		parent = find_child_by_id(parent_id)
		if parent is None:
			raise ValueError(f"Parent category id {parent_id} not found.")

	new_id = str(get_next_class_id())
	ET.SubElement(parent, 'child', {'name': name, 'id': new_id})
	return new_id


def rename_category(cat_id, new_name):
	"""Rename an existing category while preserving its unique id."""
	new_name = (new_name or "").strip()
	if not new_name:
		raise ValueError("Category name is required.")

	node = find_child_by_id(cat_id)
	if node is None:
		raise ValueError(f"Category id {cat_id} not found.")

	node.attrib['name'] = new_name


def move_category(cat_id, new_parent_id=None):
	"""Move an existing category to a new parent (or root if None/empty)."""
	node = find_child_by_id(cat_id)
	if node is None:
		raise ValueError(f"Category id {cat_id} not found.")

	if new_parent_id is None or str(new_parent_id).strip() == "":
		target = root
	else:
		target_id = str(new_parent_id).strip()
		if target_id == str(cat_id):
			raise ValueError("Cannot move a category into itself.")
		target = find_child_by_id(target_id)
		if target is None:
			raise ValueError(f"Destination category id {target_id} not found.")
		# Prevent moving into any descendant
		if target_id in get_class_children(cat_id):
			raise ValueError("Cannot move a category into one of its own subcategories.")

	current_parent = find_parent_of(node)
	if current_parent is target:
		return

	if current_parent is not None:
		current_parent.remove(node)
	target.append(node)


def delete_category(cat_id):
	"""Delete a category (must have no children)."""
	node = find_child_by_id(cat_id)
	if node is None:
		raise ValueError(f"Category id {cat_id} not found.")
	if len(node) > 0:
		raise ValueError("Cannot delete a category that has subcategories. Delete or move its subcategories first.")

	parent = find_parent_of(node)
	if parent is None:
		raise ValueError(f"Could not find parent for category id {cat_id}.")
	parent.remove(node)
