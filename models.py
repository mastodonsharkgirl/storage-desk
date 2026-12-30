"""Read-only inventory of model weights and local cache objects.

Only parse bounded Ollama manifests. Never load, import, or deserialize a model.
"""

import collections
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import time

MIB = 1024**2
MAX_HASH = 96 * 1024**3
MAX_HASH_SECONDS = 260
SKIP_ATTR = 0x400 | 0x1000 | 0x40000 | 0x400000
HEAVY = {
    ".gguf",
    ".ggml",
    ".safetensors",
    ".ckpt",
    ".onnx",
    ".onnx_data",
    ".pt",
    ".pth",
    ".tflite",
    ".h5",
    ".keras",
    ".mlmodel",
    ".pb",
    ".caffemodel",
    ".pdiparams",
    ".openvino",
    ".ot",
    ".weights",
    ".gguf2",
    ".pkl",
    ".pickle",
    ".joblib",
    ".ort",
    ".coreml",
    ".sft",
    ".engine",
}
MANIFESTS = {"manifests", "manifests-v2"}
IGNORE_DIRS = {
    ".git",
    ".svn",
    ".hg",
    "node_modules",
    "$recycle.bin",
    "system volume information",
}
HEX = re.compile(r"^(?:sha256-)?(?:[a-f0-9]{64}|[a-f0-9]{40})$")
BIN = re.compile(
    r"model|whisper|speech|llama|qwen|ggml|pytorch|transformer|decoder|encoder|diffusion|tokenizer|bert|gguf|openvino|unet|vae|lora"
)
DIGEST = re.compile(r"^sha256:([a-fA-F0-9]{64})$")


def fixed(path):
    if os.name != "nt":
        return True
    import ctypes

    root = Path(path).anchor
    return bool(
        re.fullmatch(r"[a-zA-Z]:\\", root)
        and ctypes.windll.kernel32.GetDriveTypeW(root) == 3
    )


def default_roots():
    return [d + ":\\" for d in "CD" if os.name == "nt" and fixed(d + ":\\")]


def safe(info):
    return not (
        stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & SKIP_ATTR
    )


def safe_parents(path):
    if not fixed(path):
        return False
    for p in reversed((path, *path.parents)):
        if not safe(p.lstat()):
            return False
    return True


def classify(path, size):
    # Models and companion objects are candidates based on name and location.
    name = path.name.lower()
    parts = tuple(x.lower() for x in path.parts)
    hf = any(p.startswith("models--") for p in parts) or "huggingface" in parts
    if path.parent.name.lower() == "blobs" and HEX.fullmatch(name):
        if name.startswith("sha256-"):
            return "Ollama"
        if hf and size >= MIB:
            return "Hugging Face"
        return None
    suffix = path.suffix.lower()
    if suffix == ".bin":
        if size < MIB or not (
            hf or BIN.search(name) or "models" in parts or "checkpoints" in parts
        ):
            return None
    elif suffix not in HEAVY or (
        suffix not in {".gguf", ".safetensors", ".tflite"} and size < MIB
    ):
        return None
    if not size:
        return None
    if any("comfyui" in p for p in parts):
        return "ComfyUI"
    if hf:
        return "Hugging Face"
    if any(p in (".lmstudio", "lm studio", "lmstudio") for p in parts):
        return "LM Studio"
    if "modelscope" in parts or ".modelscope" in parts:
        return "ModelScope"
    if ".ollama" in parts:
        return "Ollama"
    if "torch" in parts:
        return "PyTorch"
    if any(
        x in parts
        for x in (
            "program files",
            "program files (x86)",
            "programdata",
            "site-packages",
            "bundled-models",
            "windowsapps",
        )
    ):
        return "Application"
    if "appdata" in parts and "temp" not in parts:
        return "Application"
    return "Standalone"


def discover(roots, progress=None):
    info = {
        "roots": [],
        "started": int(time.time()),
        "scanned": 0,
        "skipped": 0,
        "errors": 0,
        "excluded": 0,
        "items": [],
        "manifests": [],
    }
    stack = []
    for s in sorted(set(map(str, roots)), key=len):
        p = Path(s)
        try:
            if not p.is_absolute() or ".." in p.parts or not safe_parents(p):
                info["skipped"] += 1
                continue
        except OSError:
            info["errors"] += 1
            continue
        if any(q == p or q in p.parents for q in stack):
            continue
        stack.append(p)
        info["roots"].append(str(p))
    while stack:
        parent = stack.pop()
        manifest = any(x.lower() in MANIFESTS for x in parent.parts)
        try:
            with os.scandir(parent) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            key = e.name.casefold()
                            if key in IGNORE_DIRS or (
                                parent == Path(parent.anchor) and key == "windows"
                            ):
                                info["excluded"] += 1
                                continue
                            if not safe(e.stat(follow_symlinks=False)):
                                info["skipped"] += 1
                                continue
                            stack.append(Path(e.path))
                            continue
                        info["scanned"] += 1
                        if info["scanned"] % 100000 == 0 and progress:
                            progress(
                                f"Checked {info['scanned']:,} local names · {len(info['items']):,} candidates"
                            )
                        name = e.name.lower()
                        suffix = os.path.splitext(name)[1]
                        if (
                            not manifest
                            and suffix not in HEAVY
                            and suffix != ".bin"
                            and parent.name.lower() != "blobs"
                        ):
                            continue
                        meta = e.stat(follow_symlinks=False)
                        if not safe(meta) or not stat.S_ISREG(meta.st_mode):
                            info["skipped"] += 1
                            continue
                        p = Path(e.path)
                        if manifest and meta.st_size <= MIB:
                            if any(
                                q.name.lower() in MANIFESTS
                                and (
                                    q.parent.name.lower() == "models"
                                    or ".ollama" in [x.lower() for x in q.parts]
                                    or any(
                                        q.parent == Path(root) for root in info["roots"]
                                    )
                                )
                                for q in p.parents
                            ):
                                info["manifests"].append(str(p))
                        engine = classify(p, meta.st_size)
                        if engine:
                            info["items"].append(
                                dict(
                                    path=str(p),
                                    bytes=meta.st_size,
                                    mtime=meta.st_mtime,
                                    engine=engine,
                                )
                            )
                    except OSError:
                        info["errors"] += 1
        except OSError:
            info["errors"] += 1
    return info


def fingerprint(meta):
    return (meta.st_dev, meta.st_ino, meta.st_mtime_ns, meta.st_size, meta.st_nlink)


def checked_meta(path):
    if not safe_parents(path):
        raise OSError("unavailable local path")
    meta = path.lstat()
    if not (safe(meta) and stat.S_ISREG(meta.st_mode)):
        raise OSError("not a local regular file")
    return meta


def manifests(paths):
    # Scope references to their own store. Identical digests in another folder
    # are independent copies, not evidence that this store still has a model.
    refs = collections.defaultdict(set)
    errors = 0
    tags = set()
    for raw in sorted(set(paths)):
        p = Path(raw)
        root = next((q for q in p.parents if q.name.casefold() in MANIFESTS), None)
        if not root:
            continue
        try:
            meta = checked_meta(p)
            if meta.st_size > MIB:
                continue
            with p.open("rb") as f:
                if fingerprint(os.fstat(f.fileno())) != fingerprint(meta):
                    raise OSError
                obj = json.loads(f.read(MIB + 1))
            if not isinstance(obj, dict) or not isinstance(obj.get("layers"), list):
                continue
            name = p.relative_to(root).as_posix()
            store = os.path.normcase(str(root.parent))
            for layer in [obj.get("config"), *obj["layers"]]:
                if isinstance(layer, dict) and isinstance(layer.get("digest"), str):
                    match = DIGEST.fullmatch(layer["digest"])
                    if match:
                        refs[store, match.group(1).lower()].add(name)
                        tags.add((store, name))
        except (OSError, ValueError, RecursionError):
            errors += 1
    return refs, len(tags), errors


def model_name(p):
    for part in p.parts:
        if part.lower().startswith("models--"):
            return part[8:].replace("--", "/")
    if p.parent.name.lower() == "blobs":
        return "Unresolved cache object"
    return p.stem


def protection(p, engine, mtime, now):
    parts = [x.lower() for x in p.parts]
    if any(
        x in {"recovery", "restore", "backups", "backup", "archive", "archives"}
        or x.endswith("-recovery")
        for x in parts
    ):
        return "Recovery or archive location. Preserve this copy."
    if engine != "Standalone":
        return (
            "Managed model or cache. Removing the file may break an existing runtime."
        )
    if mtime >= now - 7 * 86400:
        return "Recent model or project output. Preserve the working copy."
    return "Project references are unknown. Review the application's model path before moving."


def digest(path, original, budget):
    """Hash a stable file through a bounded single-reader queue."""
    if budget["left"] < original.st_size or time.monotonic() >= budget["end"]:
        return None
    hasher = hashlib.sha256()
    if fingerprint(checked_meta(path)) != fingerprint(original):
        raise OSError
    with path.open("rb") as f:
        if fingerprint(os.fstat(f.fileno())) != fingerprint(original):
            raise OSError
        size = original.st_size
        while size:
            if time.monotonic() >= budget["end"]:
                return None
            piece = f.read(min(2 * MIB, size))
            if not piece:
                raise OSError
            size -= len(piece)
            budget["left"] -= len(piece)
            hasher.update(piece)
            if len(piece) == 2 * MIB:
                time.sleep(0.002)
        if fingerprint(os.fstat(f.fileno())) != fingerprint(original):
            raise OSError
    if fingerprint(checked_meta(path)) != fingerprint(original):
        raise OSError
    return hasher.hexdigest()


def inventory(info, progress=None, hash_limit=MAX_HASH, *, receipt_sizes=()):
    refs, tags, manifest_errors = manifests(info.pop("manifests"))
    info.update(
        bytes=0,
        duplicateBytes=0,
        hashBytes=0,
        limited=False,
        manifests=tags,
        manifestErrors=manifest_errors,
        unresolved=0,
        sharedBytes=0,
        duplicateGroups=0,
        unverified=0,
    )
    now = int(time.time())
    candidates = collections.defaultdict(list)
    found = set()
    shared = set()
    raw = info["items"]
    info["items"] = []
    for item in raw:
        p = Path(item["path"])
        engine = classify(p, item["bytes"])
        if not engine:
            continue
        item["engine"] = engine
        try:
            meta = checked_meta(p)
        except OSError:
            info["errors"] += 1
            continue
        if (meta.st_size, meta.st_mtime) != (item["bytes"], item["mtime"]):
            info["skipped"] += 1
            continue
        links = meta.st_nlink
        item.update(
            drive=p.drive.rstrip(":").upper(),
            links=links,
            name=model_name(p),
            references=[],
            sha256="",
            state="unique size",
            duplicateOf="",
            potential=0,
            protected=True,
            reason=protection(p, engine, item["mtime"], now),
        )
        if engine == "Ollama" and p.parent.name.lower() == "blobs":
            key = (
                os.path.normcase(str(p.parent.parent)),
                p.name.lower().removeprefix("sha256-"),
            )
            found.add(key)
            item["references"] = sorted(refs.get(key, ()))
            if item["references"]:
                item["name"] = item["references"][0]
                item["reason"] = (
                    "Referenced by Ollama manifests. Keep the shared object."
                )
            else:
                item["reason"] = (
                    "No matching manifest observed in this store. This does not prove the blob is unused."
                )
        info["items"].append(item)
        if links != 1 or not meta.st_ino:
            item.update(
                state="shared hardlink" if links > 1 else "not verified",
                reason="Shared or uncertain file identity. No savings credited for this path.",
            )
            identity = (meta.st_dev, meta.st_ino)
            if meta.st_ino and identity not in shared:
                shared.add(identity)
                info["bytes"] += meta.st_size
                info["sharedBytes"] += meta.st_size
            continue
        info["bytes"] += meta.st_size
        candidates[meta.st_size].append((p, meta, item))
    info["unresolved"] = len(set(refs) - found)
    budget = {"left": hash_limit, "end": time.monotonic() + MAX_HASH_SECONDS}
    receipt_sizes = set(receipt_sizes)
    # Local duplicate checks take priority over optional historical comparisons.
    preferred = sorted(
        candidates.items(), key=lambda x: (len(x[1]) > 1, x[0]), reverse=True
    )
    for size, bucket in preferred:
        if len(bucket) < 2 and size not in receipt_sizes:
            continue
        if progress:
            progress(f"Checking {len(bucket)} model object(s) of {size:,} bytes")
        hashes = collections.defaultdict(list)
        for p, meta, item in bucket:
            try:
                value = digest(p, meta, budget)
                if value is None:
                    info["limited"] = True
                    item.update(
                        state="not verified",
                        reason="Verification budget reached. No savings credited.",
                    )
                else:
                    item["sha256"] = value
                    item["state"] = (
                        "verified distinct" if len(bucket) > 1 else "unique size"
                    )
                    hashes[value].append((p, meta, item))
            except OSError:
                info["errors"] += 1
                item.update(
                    state="changed",
                    reason="Changed or became unreadable during verification.",
                )
        partial = any(not x["sha256"] for _, _, x in bucket)
        for members in hashes.values():
            stable = []
            for p, meta, item in members:
                try:
                    if fingerprint(checked_meta(p)) != fingerprint(meta):
                        raise OSError
                    stable.append(item)
                except OSError:
                    info["errors"] += 1
                    item.update(
                        sha256="", state="changed", reason="Changed during comparison."
                    )
            if len(stable) < 2:
                if stable and partial:
                    stable[0]["state"] = "not verified"
                continue
            info["duplicateGroups"] += 1
            # Keep the managed path first for comparison. The ordering never
            # grants deletion permission or claims that the extra path is idle.
            stable.sort(
                key=lambda x: (
                    not x["references"],
                    x["engine"] == "Standalone",
                    x["path"].casefold(),
                )
            )
            for idx, item in enumerate(stable):
                item["state"] = "verified duplicate"
                if idx:
                    item["duplicateOf"] = stable[0]["path"]
                    item["potential"] = size
                    info["duplicateBytes"] += size
    info["hashBytes"] = hash_limit - budget["left"]
    info["items"].sort(key=lambda x: (-x["bytes"], x["path"].casefold()))
    info["unverified"] = sum(
        x["state"] in ("not verified", "changed") for x in info["items"]
    )
    info["finished"] = int(time.time())
    return info


def scan(roots, progress=None, *, receipt_sizes=()):
    """Inspect local roots and optionally hash sizes known from a private ledger.

    Equal lengths alone never establish a match. Caller compares any computed
    digest to a receipt independently and must verify remote availability.
    """
    return inventory(discover(roots, progress), progress, receipt_sizes=receipt_sizes)


def save(report):
    folder = Path(os.environ["LOCALAPPDATA"]) / "Storage Desk" / "Monitor"
    folder.mkdir(parents=True, exist_ok=True)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=folder, delete=False
        ) as f:
            temp = Path(f.name)
            json.dump(report, f, ensure_ascii=True)
        temp.replace(folder / "models.json")
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


if __name__ == "__main__":
    save(scan(default_roots(), print))
