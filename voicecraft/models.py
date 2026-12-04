"""RVC model library: discover, import, rename, archive and profile models.

Each model lives in ``assets/models/<name>/`` with one ``.pth`` file, an
optional ``.index`` file, an optional image (``.jpg``/``.png``) and a
``model.json`` profile written by VoiceCraft.  Model weights are never
modified or unpickled: VoiceCraft only copies files and reads their size,
hash and ZIP table of contents.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

PROFILE_NAME = "model.json"
TRASH_DIR = "_trash"
IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png", ".webp")
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _\-\.]{0,63}$")
_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}

PROFILE_DEFAULTS = {
    "display_name": "",
    "voice_f0_hz": 0.0,      # the model's typical voice pitch; 0 = unknown
    "voice_type": "",         # free text, e.g. 男性 / 女性 / 中性的
    "notes": "",
    "pitch": 0.0,
    "index_rate": 0.65,
    "protect": 0.33,
    "rms_mix": 0.25,
    "f0_detector": "rmvpe",
    "silent_threshold_db": -60.0,
}
PROFILE_LIMITS = {
    "voice_f0_hz": (0.0, 1000.0),
    "pitch": (-24.0, 24.0),
    "index_rate": (0.0, 1.0),
    "protect": (0.0, 0.5),
    "rms_mix": (0.0, 1.0),
    "silent_threshold_db": (-100.0, 0.0),
}


class ModelError(RuntimeError):
    """A user-facing error (message is shown in the GUI)."""


@dataclass
class ModelEntry:
    name: str
    path: Path
    pth_files: list = field(default_factory=list)
    index_files: list = field(default_factory=list)
    image: Path | None = None
    profile: dict = field(default_factory=dict)

    @property
    def pth(self) -> Path | None:
        return self.pth_files[0] if self.pth_files else None

    @property
    def index(self) -> Path | None:
        return self.index_files[0] if self.index_files else None

    @property
    def label(self) -> str:
        shown = self.profile.get("display_name") or self.name
        return shown if shown == self.name else f"{shown}（{self.name}）"

    def problems(self) -> list[str]:
        issues = []
        if not self.pth_files:
            issues.append(".pth ファイルがありません")
        if len(self.pth_files) > 1:
            issues.append(".pth ファイルが複数あります（先頭の1つを使います）")
        if not self.index_files:
            issues.append(".index ファイルがありません（なくても変換はできますが、声の再現度が下がります）")
        if len(self.index_files) > 1:
            issues.append(".index ファイルが複数あります（先頭の1つを使います）")
        return issues


# ---------------------------------------------------------------- names

def validate_name(name: str) -> str:
    name = (name or "").strip()
    if not _NAME_RE.match(name) or name.endswith(".") or name.lower() in _RESERVED or name == TRASH_DIR:
        raise ModelError("モデル名は半角英数字で始め、英数字・スペース・_ - . のみ（64文字以内）で指定してください。")
    return name


# ---------------------------------------------------------------- profiles

def normalize_profile(data: dict) -> dict:
    profile = dict(PROFILE_DEFAULTS)
    for key, default in PROFILE_DEFAULTS.items():
        if key not in data:
            continue
        value = data[key]
        if isinstance(default, float):
            try:
                value = float(value)
            except (TypeError, ValueError):
                continue
            low, high = PROFILE_LIMITS[key]
            value = max(low, min(high, value))
        else:
            value = str(value)
        profile[key] = value
    return profile


def load_profile(model_dir: Path) -> dict:
    path = Path(model_dir) / PROFILE_NAME
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return normalize_profile(data)
    except (OSError, json.JSONDecodeError):
        pass
    return dict(PROFILE_DEFAULTS)


def save_profile(model_dir: Path, profile: dict) -> dict:
    clean = normalize_profile(profile)
    path = Path(model_dir) / PROFILE_NAME
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(clean, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    return clean


# ---------------------------------------------------------------- discovery

def scan_model(model_dir: Path) -> ModelEntry:
    model_dir = Path(model_dir)
    files = sorted(p for p in model_dir.iterdir() if p.is_file() and not p.name.startswith("."))
    entry = ModelEntry(
        name=model_dir.name,
        path=model_dir,
        pth_files=[p for p in files if p.suffix.lower() == ".pth"],
        index_files=[p for p in files if p.suffix.lower() == ".index"],
        image=next((p for p in files if p.suffix.lower() in IMAGE_SUFFIXES), None),
        profile=load_profile(model_dir),
    )
    return entry


def list_models(root: Path) -> list[ModelEntry]:
    root = Path(root)
    if not root.is_dir():
        return []
    entries = []
    for d in sorted(root.iterdir(), key=lambda p: p.name.lower()):
        if d.is_dir() and d.name != TRASH_DIR and not d.name.startswith("."):
            entries.append(scan_model(d))
    return entries


def file_details(path: Path, with_hash: bool = False) -> dict:
    """Size, optional SHA-256 and, for ZIP-based .pth files, the archive's entry names.

    The .pth contents are never unpickled (unpickling untrusted files can run code).
    """
    path = Path(path)
    info = {"name": path.name, "bytes": path.stat().st_size}
    if with_hash:
        h = hashlib.sha256()
        with path.open("rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
        info["sha256"] = h.hexdigest()
    if path.suffix.lower() == ".pth":
        info["format"] = "zip (PyTorch)" if zipfile.is_zipfile(path) else "legacy / unknown"
    return info


def human_size(n: int) -> str:
    size = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{n} B"


# ---------------------------------------------------------------- changes

def import_model(root: Path, name: str, pth_src: Path, index_src: Path | None = None,
                 image_src: Path | None = None, profile: dict | None = None) -> ModelEntry:
    """Copy model files into ``root/<name>/``. Never overwrites an existing model."""
    name = validate_name(name)
    pth_src = Path(pth_src)
    if pth_src.suffix.lower() != ".pth" or not pth_src.is_file():
        raise ModelError(".pth ファイルを指定してください。")
    if index_src is not None:
        index_src = Path(index_src)
        if index_src.suffix.lower() != ".index" or not index_src.is_file():
            raise ModelError(".index ファイルを指定してください。")
    if image_src is not None:
        image_src = Path(image_src)
        if image_src.suffix.lower() not in IMAGE_SUFFIXES or not image_src.is_file():
            raise ModelError("画像は .jpg / .png / .webp を指定してください。")
    root = Path(root)
    target = root / name
    if target.exists():
        raise ModelError(f"「{name}」は既にあります。別の名前を指定してください。")
    root.mkdir(parents=True, exist_ok=True)
    staging = root / f".importing-{name}"
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir()
    try:
        shutil.copy2(pth_src, staging / f"{name}.pth")
        if index_src is not None:
            shutil.copy2(index_src, staging / f"{name}.index")
        if image_src is not None:
            shutil.copy2(image_src, staging / f"{name}{image_src.suffix.lower()}")
        save_profile(staging, {**(profile or {}), "display_name": (profile or {}).get("display_name") or name})
        staging.rename(target)
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return scan_model(target)


def add_file(entry: ModelEntry, src: Path) -> ModelEntry:
    """Add or replace the model's .index or image. The old file is archived, not deleted."""
    src = Path(src)
    suffix = src.suffix.lower()
    if suffix == ".index":
        existing = entry.index_files
    elif suffix in IMAGE_SUFFIXES:
        existing = [entry.image] if entry.image else []
    else:
        raise ModelError(".index または画像ファイルを指定してください（.pth は新しいモデルとして追加してください）。")
    if not src.is_file():
        raise ModelError("ファイルが見つかりません。")
    for old in existing:
        _archive(entry.path.parent, old, f"{entry.name}-replaced")
    shutil.copy2(src, entry.path / f"{entry.name}{suffix}")
    return scan_model(entry.path)


def install_generated_index(entry: ModelEntry, generated: Path) -> Path:
    """Move a freshly generated .index (inside the model folder) into place; archive the old one."""
    generated = Path(generated)
    if generated.suffix.lower() != ".index" or not generated.is_file():
        raise ModelError("生成された .index が見つかりません。")
    for old in entry.index_files:
        if old.resolve() != generated.resolve():
            _archive(entry.path.parent, old, f"{entry.name}-replaced")
    final = entry.path / f"{entry.name}.index"
    generated.replace(final)
    return final


def rename_model(root: Path, old: str, new: str) -> ModelEntry:
    new = validate_name(new)
    root = Path(root)
    src, dst = root / old, root / new
    if not src.is_dir():
        raise ModelError(f"「{old}」が見つかりません。")
    if dst.exists():
        raise ModelError(f"「{new}」は既にあります。")
    src.rename(dst)
    profile = load_profile(dst)
    if not profile.get("display_name") or profile["display_name"] == old:
        profile["display_name"] = new
        save_profile(dst, profile)
    return scan_model(dst)


def _archive(root: Path, path: Path, label: str) -> Path:
    trash = Path(root) / TRASH_DIR
    trash.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = trash / f"{label}-{stamp}-{Path(path).name}"
    n = 1
    while dest.exists():
        dest = trash / f"{label}-{stamp}-{n}-{Path(path).name}"
        n += 1
    shutil.move(str(path), str(dest))
    return dest


def archive_model(root: Path, name: str) -> Path:
    """Move a model folder into assets/models/_trash instead of deleting it."""
    src = Path(root) / name
    if not src.is_dir() or name == TRASH_DIR:
        raise ModelError(f"「{name}」が見つかりません。")
    return _archive(root, src, "model")
