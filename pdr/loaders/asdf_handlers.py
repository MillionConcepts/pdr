"""
Pointy-end functions for reading ASDF files in "primary" mode (i.e., directly
from the file's own tree, without a supporting PDS3 or PDS4 label). Like
`pdr.loaders.handlers`, these primarily wrap an external library (`asdf`).
Nothing in this module should be imported at module level by code that is
reachable when reading non-ASDF files; `asdf` is an optional dependency.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Hashable, TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path
    import pandas as pd
    import numpy as np
    from asdf import AsdfFile

ASDF_OBJECT_SEPARATOR = "/"
"""Separator used to turn paths through an ASDF tree into object names."""


def open_asdf(fn: str | Path) -> AsdfFile:
    """
    Open an ASDF file with `asdf`. Array blocks are lazily loaded, so the
    returned `AsdfFile` must be kept open for as long as its array nodes are
    in use.

    We deliberately use `asdf`'s default (non-strict) extension check: if the
    file was written with extensions that are not installed (e.g. mission
    datamodel packages), `asdf` warns and returns the affected nodes as raw
    tagged structures, which we can still expose as metadata.
    """
    try:
        import asdf
    except ImportError:
        raise ModuleNotFoundError(
            "Reading ASDF files requires the optional asdf dependency."
        )
    try:
        return asdf.open(fn)
    except ValueError as ex:
        # asdf raises ValueError for things that don't look like ASDF at all
        raise OSError(f"Can't interpret {fn} as an ASDF file: {ex}") from ex


def _data_object_types() -> tuple[type, ...]:
    """
    Types of tree nodes that we always treat as data objects (as opposed to
    metadata): the lazy array nodes that `asdf` returns, and `astropy` tables.
    `astropy` is only imported if it is available -- if it is not, `asdf`
    will not have been able to deserialize astropy tables anyway. (In-memory
    `numpy.ndarray`s are handled separately by `_is_data_object()`.)
    """
    from asdf.tags.core import NDArrayType

    types = [NDArrayType]
    try:
        from astropy.table import Table

        types.append(Table)
    except ImportError:
        pass
    return tuple(types)


def _is_data_object(node: Any, datatypes: tuple[type, ...]) -> bool:
    """
    Is this tree node a data object? In addition to `datatypes`, in-memory
    arrays count, but only if they have at least one dimension: this keeps
    scalar `astropy` Quantities (which are 0-d `ndarray` subclasses, and are
    common in mission metadata, e.g. exposure times) in the metadata.
    """
    import numpy as np

    if isinstance(node, datatypes):
        return True
    return isinstance(node, np.ndarray) and node.ndim >= 1


def _is_container(node: Any) -> bool:
    return isinstance(node, (Mapping, list, tuple))


def _walk(
    node: Any,
    path: tuple[Hashable, ...],
    datatypes: tuple[type, ...],
    objects: dict[str, Any],
    params: list[str],
    seen: set[int],
) -> Any:
    """
    Recursive worker for `unpack_asdf_tree()`. Adds data objects to `objects`
    and key names to `params` in place; returns the metadata version of
    `node` (i.e., `node` with all data objects removed, and all mappings
    converted to plain `dict`s with string keys).
    """
    if not _is_container(node):
        return node
    # ASDF trees can contain shared references, including cycles; don't
    # recurse into any container that is already on the current path.
    if id(node) in seen:
        return None
    seen = seen | {id(node)}
    if isinstance(node, Mapping):
        children = [(str(k), v) for k, v in node.items()]
    else:
        children = [(str(i), v) for i, v in enumerate(node)]
    out = {}
    for key, child in children:
        child_path = (*path, key)
        if _is_data_object(child, datatypes):
            objects[ASDF_OBJECT_SEPARATOR.join(child_path)] = child
            continue
        if isinstance(node, Mapping):
            params.append(key)
        out[key] = _walk(child, child_path, datatypes, objects, params, seen)
    if isinstance(node, Mapping):
        return out
    return list(out.values())


def unpack_asdf_tree(
    asdf_file: AsdfFile,
) -> tuple[dict[str, Any], list[str], dict[str, Any]]:
    """
    Split the tree of an ASDF file into data objects and metadata. Returns a
    three-element tuple:

    1. a nested `dict` of everything in the tree that is not a data object,
    2. a flattened list of all keys in that dict, at all levels of nesting
       (this is suitable for constructing a `pdr.Metadata` object from
       elements 1 and 2),
    3. a `dict` mapping object names to (not-yet-loaded) tree nodes. Object
       names are paths through the tree, joined by `ASDF_OBJECT_SEPARATOR`.
       Data objects are arrays (`numpy.ndarray`, or the lazy array nodes
       that `asdf` returns) and `astropy` tables.

    We do not use `AsdfFile.search()` for this because it can greedily load
    array blocks.
    """
    objects, params = {}, []
    metadata = _walk(
        asdf_file.tree, (), _data_object_types(), objects, params, set()
    )
    return metadata, params, objects


def avoid_reserved_names(
    objects: dict[str, Any], reserved: set[str]
) -> dict[str, Any]:
    """
    Rename objects whose names would collide with attributes of `Data`
    (e.g. a top-level array named "index" or "metadata") by appending "_"
    until they are unique. `Data` stores loaded objects as attributes, so
    such a collision would otherwise either clobber the attribute or make the
    object impossible to load.
    """
    # names that don't collide never change; renamed ones also avoid all
    # original names, so they can't displace an object that already had
    # the suffixed name
    taken = reserved | set(objects)
    renamed = {}
    for name, node in objects.items():
        if name in reserved:
            while name in taken or name in renamed:
                name = f"{name}_"
        renamed[name] = node
    return renamed


def handle_asdf_object(node: Any) -> np.ndarray | pd.DataFrame:
    """
    Convert a data object from an ASDF tree to the type `pdr` conventionally
    returns for that kind of object: `numpy.ndarray` for arrays,
    `pandas.DataFrame` for tables. This is where lazy array blocks are
    actually read.

    Masked arrays are returned as `numpy.ma.MaskedArray`. Other `ndarray`
    subclasses are returned as plain `ndarray`s; in particular, the units of
    `astropy` Quantities are dropped.
    """
    import numpy as np
    from asdf.tags.core import NDArrayType

    try:
        from astropy.table import Table
    except ImportError:
        Table = None
    if Table is not None and isinstance(node, Table):  # incl. QTable
        try:
            return node.to_pandas()
        except ValueError:
            # multidimensional columns, etc.
            from pdr.pd_utils import structured_array_to_df

            array = node.as_array()
            frame = structured_array_to_df(np.asarray(array))
            if np.ma.isMaskedArray(array):
                mask = structured_array_to_df(np.ma.getmaskarray(array))
                frame = frame.mask(mask)
            return frame
    if isinstance(node, NDArrayType):
        # unlike np.asarray(), indexing preserves masks
        node = node[...]
    if isinstance(node, np.ma.MaskedArray):
        return node
    return np.asarray(node)
