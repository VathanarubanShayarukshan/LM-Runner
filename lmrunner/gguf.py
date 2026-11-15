"""Minimal GGUF metadata reader used for model inspection and compatibility checks."""
from __future__ import annotations

import struct
from pathlib import Path

MAGIC = 0x46554747  # GGUF

# GGUF metadata value types
T_UINT8, T_INT8, T_UINT16, T_INT16, T_UINT32, T_INT32, T_FLOAT32, T_BOOL, T_STRING, T_ARRAY, T_UINT64, T_INT64, T_FLOAT64 = range(13)

_FIXED = {
    T_UINT8: ("<B", 1),
    T_INT8: ("<b", 1),
    T_UINT16: ("<H", 2),
    T_INT16: ("<h", 2),
    T_UINT32: ("<I", 4),
    T_INT32: ("<i", 4),
    T_FLOAT32: ("<f", 4),
    T_BOOL: ("<?", 1),
    T_UINT64: ("<Q", 8),
    T_INT64: ("<q", 8),
    T_FLOAT64: ("<d", 8),
}

GGML_TYPE_NAMES = {
    0: "F32",
    1: "F16",
    2: "Q4_0",
    3: "Q4_1",
    6: "Q5_0",
    7: "Q5_1",
    8: "Q8_0",
    9: "Q8_1",
    10: "Q2_K",
    11: "Q3_K",
    12: "Q4_K",
    13: "Q5_K",
    14: "Q6_K",
    15: "Q8_K",
    16: "IQ2_XXS",
    17: "IQ2_XS",
    18: "IQ3_XXS",
    19: "IQ1_S",
    20: "IQ4_NL",
    21: "IQ3_S",
    22: "IQ2_S",
    23: "IQ4_XS",
    24: "I8",
    25: "I16",
    26: "I32",
    27: "I64",
    28: "F64",
    29: "IQ1_M",
    30: "BF16",
    31: "Q4_0_4_4",
    32: "Q4_0_4_8",
    33: "Q4_0_8_8",
    34: "TQ1_0",
    35: "TQ2_0",
    36: "IQ4_NL_4_4",
    37: "IQ4_NL_4_8",
    38: "IQ4_NL_8_8",
    39: "MXFP4",
}

FILE_TYPE_NAMES = {
    0: "F32",
    1: "F16",
    2: "Q4_0",
    3: "Q4_1",
    7: "Q8_0",
    8: "Q5_0",
    9: "Q5_1",
    10: "Q2_K",
    11: "Q3_K_S",
    12: "Q3_K_M",
    13: "Q3_K_L",
    14: "Q4_K_S",
    15: "Q4_K_M",
    16: "Q5_K_S",
    17: "Q5_K_M",
    18: "Q6_K",
    19: "IQ2_XXS",
    20: "IQ2_XS",
    21: "Q2_K_S",
    22: "IQ3_XXS",
    23: "IQ1_S",
    24: "IQ4_NL",
    25: "IQ3_S",
    26: "IQ3_M",
    27: "IQ2_S",
    28: "IQ2_M",
    29: "IQ4_XS",
    30: "IQ1_M",
    31: "BF16",
    32: "Q4_0_4_4",
    33: "Q4_0_4_8",
    34: "Q4_0_8_8",
    35: "TQ1_0",
    36: "TQ2_0",
    37: "IQ4_NL_4_4",
    38: "IQ4_NL_4_8",
    39: "IQ4_NL_8_8",
    40: "MXFP4",
}


def _read_string(f) -> str:
    length = struct.unpack("<Q", f.read(8))[0]
    if length > 64 * 1024 * 1024:
        raise ValueError("GGUF string too large")
    return f.read(length).decode("utf-8", errors="replace")


def _skip_value(f, vtype: int) -> None:
    if vtype in _FIXED:
        _, size = _FIXED[vtype]
        f.seek(size, 1)
        return
    if vtype == T_STRING:
        length = struct.unpack("<Q", f.read(8))[0]
        f.seek(length, 1)
        return
    if vtype == T_ARRAY:
        etype, count = struct.unpack("<IQ", f.read(12))
        if etype in _FIXED:
            f.seek(_FIXED[etype][1] * count, 1)
        elif etype == T_STRING:
            for _ in range(count):
                length = struct.unpack("<Q", f.read(8))[0]
                f.seek(length, 1)
        elif etype == T_ARRAY:
            for _ in range(count):
                _skip_value(f, T_ARRAY)
        else:
            raise ValueError(f"Unknown GGUF array element type {etype}")
        return
    raise ValueError(f"Unknown GGUF value type {vtype}")


def _read_value(f, vtype: int):
    if vtype in _FIXED:
        fmt, size = _FIXED[vtype]
        return struct.unpack(fmt, f.read(size))[0]
    if vtype == T_STRING:
        return _read_string(f)
    # Arrays are skipped: we only need scalar metadata.
    _skip_value(f, vtype)
    return None


def read_gguf(path: str | Path) -> dict:
    path = Path(path)
    size = path.stat().st_size
    info = {
        "path": str(path),
        "name": path.stem,
        "size_bytes": size,
        "arch": "",
        "context_length": 0,
        "block_count": 0,
        "head_count": 0,
        "head_count_kv": 0,
        "embedding_length": 0,
        "file_type": None,
        "quant": "",
        "params": 0,
        "tensor_count": 0,
        "tokenizer_model": "",
        "eos_token": "",
        "error": "",
    }
    try:
        with path.open("rb") as f:
            magic = struct.unpack("<I", f.read(4))[0]
            if magic != MAGIC:
                info["error"] = "Not a GGUF file"
                return info
            version = struct.unpack("<I", f.read(4))[0]
            info["version"] = version
            tensor_count, kv_count = struct.unpack("<QQ", f.read(16))
            info["tensor_count"] = tensor_count
            meta: dict = {}
            for _ in range(kv_count):
                key = _read_string(f)
                vtype = struct.unpack("<I", f.read(4))[0]
                if key in {
                    "general.architecture",
                    "general.name",
                    "general.file_type",
                    "tokenizer.ggml.model",
                    "tokenizer.ggml.eos_token",
                } or key.endswith(
                    (
                        ".context_length",
                        ".block_count",
                        ".attention.head_count",
                        ".attention.head_count_kv",
                        ".embedding_length",
                        ".rope.dimension_count",
                        ".attention.key_length",
                        ".attention.value_length",
                    )
                ):
                    meta[key] = _read_value(f, vtype)
                else:
                    _skip_value(f, vtype)

            # Tensor table — sum dimensions to estimate parameter count.
            params = 0
            type_counts: dict[int, int] = {}
            for _ in range(tensor_count):
                _name = _read_string(f)
                n_dims = struct.unpack("<I", f.read(4))[0]
                dims = struct.unpack("<" + "Q" * n_dims, f.read(8 * n_dims)) if n_dims else ()
                gtype = struct.unpack("<I", f.read(4))[0]
                f.seek(8, 1)  # offset
                count = 1
                for d in dims:
                    count *= int(d)
                params += count
                type_counts[gtype] = type_counts.get(gtype, 0) + 1

        arch = str(meta.get("general.architecture") or "")
        info["arch"] = arch
        info["name"] = str(meta.get("general.name") or path.stem)
        info["tokenizer_model"] = str(meta.get("tokenizer.ggml.model") or "")
        info["eos_token"] = str(meta.get("tokenizer.ggml.eos_token") or "")
        if arch:
            info["context_length"] = int(meta.get(f"{arch}.context_length") or 0)
            info["block_count"] = int(meta.get(f"{arch}.block_count") or 0)
            info["head_count"] = int(meta.get(f"{arch}.attention.head_count") or 0)
            info["head_count_kv"] = int(
                meta.get(f"{arch}.attention.head_count_kv") or info["head_count"] or 0
            )
            info["embedding_length"] = int(meta.get(f"{arch}.embedding_length") or 0)
        file_type = meta.get("general.file_type")
        if isinstance(file_type, int):
            info["file_type"] = file_type
            info["quant"] = FILE_TYPE_NAMES.get(file_type, f"FTYPE_{file_type}")
        if not info["quant"] and type_counts:
            # Pick the most common non-F32 tensor type as a fallback.
            common = max(
                ((t, n) for t, n in type_counts.items() if t != 0),
                key=lambda pair: pair[1],
                default=(0, 0),
            )[0]
            info["quant"] = GGML_TYPE_NAMES.get(common, f"TYPE_{common}")
        info["params"] = int(params)
        info["has_mmproj"] = any(str(x).endswith(".gguf") for x in [])
    except Exception as exc:  # corrupt or partially downloaded file
        info["error"] = str(exc)
    return info


def quant_from_filename(name: str) -> str:
    import re

    upper = name.upper()
    patterns = [
        "IQ1_S",
        "IQ1_M",
        "IQ2_XXS",
        "IQ2_XS",
        "IQ2_S",
        "IQ2_M",
        "IQ3_XXS",
        "IQ3_S",
        "IQ3_M",
        "IQ4_NL",
        "IQ4_XS",
        "Q2_K",
        "Q3_K_S",
        "Q3_K_M",
        "Q3_K_L",
        "Q4_K_S",
        "Q4_K_M",
        "Q4_K",
        "Q4_0",
        "Q4_1",
        "Q5_K_S",
        "Q5_K_M",
        "Q5_K",
        "Q5_0",
        "Q5_1",
        "Q6_K",
        "Q8_0",
        "BF16",
        "F16",
        "F32",
    ]
    for pattern in patterns:
        if re.search(rf"(?<![A-Z0-9]){re.escape(pattern)}(?![A-Z0-9])", upper):
            return pattern
    return ""
