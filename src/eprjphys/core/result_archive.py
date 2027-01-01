"""Bounded, pickle-free result snapshots with sealed manifest and member hashes."""

import hashlib
import io
import json
import math
import zipfile
from pathlib import Path

import numpy as np

from .watermark import (
    build_auto_watermark_payload,
    embed_zip_watermark,
    extract_zip_watermark,
    seal_structured_dict,
    verify_structured_dict,
)
from .zip_guard import ZipByteBudget, read_guarded_zip_member

LIMIT = 128 * 1024**2


def save_result(path: Path, result):
    files = {}

    def pack(item):
        if isinstance(item, dict):
            return {k: pack(v) for k, v in item.items()}
        if isinstance(item, list):
            if len(item) > 16 and isinstance(item[0], (int, float)):
                a = np.array(item)
                if a.dtype.kind in "fiu":
                    key = f"arrays/{len(files)}.npy"
                    data = io.BytesIO()
                    np.save(data, a, allow_pickle=False)
                    files[key] = data.getvalue()
                    return {"$array": key, "sha256": hashlib.sha256(files[key]).hexdigest()}
            return [pack(v) for v in item]
        return item

    payload = build_auto_watermark_payload(surface="cli", carrier="struct_seal")
    root = dict(version=1, result=pack(result))
    if payload is not None:
        root = seal_structured_dict(root, payload)
    files["manifest.json"] = json.dumps(root, sort_keys=True, allow_nan=False).encode()
    if sum(map(len, files.values())) > LIMIT or len(files) > 4096:
        raise ValueError("Result exceeds archive limit")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, blob in files.items():
            archive.writestr(name, blob)
    if payload is not None:
        embed_zip_watermark(buf.getvalue(), path, payload)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(buf.getvalue())


def open_result(path: Path):
    if path.stat().st_size > LIMIT:
        raise ValueError("Oversized result archive")
    data = path.read_bytes()
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = set(z.namelist())
        if (
            len(names) != len(z.infolist())
            or len(names) > 4096
            or sum(m.file_size for m in z.infolist()) > LIMIT
        ):
            raise ValueError("Invalid archive size or duplicate member")
        if extract_zip_watermark(data, require_valid_mac=False) is not None and not extract_zip_watermark(
            data, require_valid_mac=True
        ):
            raise ValueError("Invalid archive seal")
        budget = ZipByteBudget()
        root = json.loads(
            read_guarded_zip_member(
                z,
                "manifest.json",
                budget,
                max_member_bytes=LIMIT,
                max_total_bytes=LIMIT,
                max_members=4096,
            )
        )
        names.remove("manifest.json")
        if root.get("version") != 1:
            raise ValueError("Invalid manifest")
        if verify_structured_dict(root, require_valid_mac=False) is not None and not verify_structured_dict(
            root, require_valid_mac=True
        ):
            raise ValueError("Invalid manifest")

        def unpack(value):
            if isinstance(value, list):
                return [unpack(v) for v in value]
            if not isinstance(value, dict):
                return value
            if "$array" not in value:
                return {k: unpack(v) for k, v in value.items()}
            key = value["$array"]
            if key not in names or not key.startswith("arrays/") or not key.endswith(".npy"):
                raise ValueError("Invalid array reference")
            names.remove(key)
            blob = read_guarded_zip_member(
                z,
                key,
                budget,
                max_member_bytes=LIMIT,
                max_total_bytes=LIMIT,
                max_members=4096,
            )
            if hashlib.sha256(blob).hexdigest() != value["sha256"]:
                raise ValueError("Array checksum mismatch")
            buf = io.BytesIO(blob)
            if np.lib.format.read_magic(buf) != (1, 0):
                raise ValueError("Unexpected array version")
            shape, _, dtype = np.lib.format.read_array_header_1_0(buf)
            if (
                len(shape) != 1
                or dtype.kind not in "fiu"
                or math.prod(shape) * dtype.itemsize != len(blob) - buf.tell()
            ):
                raise ValueError("Invalid numeric payload")
            return np.frombuffer(buf.read(), dtype=dtype).tolist()

        result = unpack(root["result"])
        if names:
            raise ValueError("Unexpected archive member")
        return result
