"""Safe manifest discovery and exact label mapping."""
import os
from pathlib import Path
import yaml


class UniqueLoader(yaml.SafeLoader):
    pass


def unique_mapping(loader, node):
    result = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node)
        if key in result:
            raise ValueError(f"duplicate manifest key: {key}")
        result[key] = loader.construct_object(value_node)
    return result


UniqueLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, unique_mapping)


def workspace(root, folder):
    root, folder = Path(root).resolve(), Path(folder)
    try:
        relative = folder.relative_to(root)
    except ValueError as exc:
        raise ValueError("mapping: workspace escapes root") from exc
    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink() or not current.is_dir() or (current / ".beads").exists() or (current / ".beads").is_symlink():
            raise ValueError("mapping: symlink, missing folder or nested tracker")
    return folder


def discover(root):
    root = Path(root).resolve()
    folders, warnings = [], []
    def scan_error(error):
        raise ValueError(f"mapping: scan failed: {error}")

    for directory, dirs, files in os.walk(root, followlinks=False, onerror=scan_error):
        folder = Path(directory)
        dirs[:] = sorted(d for d in dirs if d not in (".git", ".beads")
                         and not (folder / d).is_symlink()
                         and not (folder / d / ".beads").exists()
                         and not (folder / d / ".beads").is_symlink())
        if ".gmap.yaml" not in files:
            continue
        manifest = folder / ".gmap.yaml"
        try:
            if manifest.is_symlink():
                raise ValueError("symlinked manifest")
            data = yaml.load(manifest.read_text(), Loader=UniqueLoader)
            if not isinstance(data, dict):
                raise ValueError("manifest must be a mapping")
            if type(data.get("version", 1)) is not int or data.get("version", 1) != 1:
                raise ValueError("unsupported version")
            if any(not isinstance(data.get(k, ""), str) for k in ("label", "name", "description")):
                raise ValueError("label/name/description must be text")
            if not data.get("label", "").strip() or data["label"] == "gmap:show":
                raise ValueError("invalid membership label")
            if "id_prefix" in data and (not isinstance(data["id_prefix"], str)
                                        or not data["id_prefix"].strip()):
                raise ValueError("id_prefix must be non-blank text")
            folders.append(dict(data, path=folder, name=data.get("name", folder.name)))
        except (OSError, ValueError, TypeError, yaml.YAMLError) as exc:
            warnings.append(f"{manifest}: {exc}")
    return folders, warnings


def mapped(record, folders):
    matches = [f for f in folders if f["label"] in record.get("labels", [])]
    if not matches:
        return None, "no matching manifest"
    if len(matches) != 1:
        return None, "conflicting manifest mappings"
    return matches[0], ""


def text(value):
    """Keep record identity raw internally; make terminal rendering inert."""
    return "".join(c if c.isprintable() else f"\\u{ord(c):04x}" for c in str(value))
