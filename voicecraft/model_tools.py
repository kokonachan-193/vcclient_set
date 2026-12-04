"""Advanced RVC model tools: read .pth metadata, blend two models, shrink a .index.

These need optional libraries (PyTorch for .pth, faiss for .index). They are
imported lazily so the rest of VoiceCraft works without them; install them
with ``setup_tools.bat``.

Safety:
* .pth files are loaded with ``torch.load(..., weights_only=True)`` only. A file
  that cannot be loaded that way is refused; VoiceCraft never falls back to a
  full (code-executing) unpickle.
* Source files are never modified. Results are written to a temporary file
  first and only then moved into place; replaced files are archived to
  ``assets/models/_trash``.
"""

from __future__ import annotations

import math
from collections import OrderedDict
from pathlib import Path
from typing import Callable, Optional

INSTALL_HINT = "setup_tools.bat を実行して追加ライブラリ（PyTorch / faiss）をインストールしてください。"
Progress = Optional[Callable[[str], None]]


class ModelToolError(RuntimeError):
    """User-facing error."""


def _torch():
    try:
        import torch  # noqa: PLC0415
    except ImportError as exc:
        raise ModelToolError("PyTorch がインストールされていません。\n" + INSTALL_HINT) from exc
    return torch


def _faiss():
    try:
        import faiss  # noqa: PLC0415
    except ImportError as exc:
        raise ModelToolError("faiss がインストールされていません。\n" + INSTALL_HINT) from exc
    return faiss


def tools_available() -> dict:
    out = {}
    for name in ("torch", "faiss"):
        try:
            __import__(name)
            out[name] = True
        except ImportError:
            out[name] = False
    return out


def _say(progress: Progress, text: str) -> None:
    if progress:
        progress(text)


# ====================================================================== .pth

def load_checkpoint(path: Path) -> dict:
    torch = _torch()
    try:
        ckpt = torch.load(str(path), map_location="cpu", weights_only=True)
    except Exception as exc:  # noqa: BLE001 - torch raises many types
        raise ModelToolError(
            f"{Path(path).name} を安全に読み込めませんでした（weights_only モード）。\n"
            "安全のため、この形式のファイルは開きません。\n" f"詳細: {exc}") from exc
    if not isinstance(ckpt, dict):
        raise ModelToolError(f"{Path(path).name} は RVC モデルの形式ではありません。")
    return ckpt


def _numel(t) -> int:
    n = getattr(t, "numel", None)
    if callable(n):
        return int(n())
    shape = getattr(t, "shape", ())
    return int(math.prod(shape)) if shape else 1


def describe_checkpoint(ckpt: dict) -> dict:
    """Summarise an RVC inference checkpoint without changing it."""
    if "weight" not in ckpt:
        kind = "学習途中のチェックポイント（G_*.pth など）。推論用モデルではありません" if "model" in ckpt \
            else "RVC 推論用モデルではない形式"
        return {"is_rvc_inference_model": False, "kind": kind, "keys": sorted(map(str, ckpt.keys()))}
    weights = ckpt["weight"]
    dtypes = sorted({str(getattr(t, "dtype", "?")).replace("torch.", "") for t in weights.values()})
    sr = ckpt.get("sr")
    f0 = ckpt.get("f0")
    version = ckpt.get("version", "v1")
    emb = weights.get("emb_g.weight")
    return {
        "is_rvc_inference_model": True,
        "kind": "RVC 推論用モデル",
        "sample_rate": str(sr) if sr is not None else "不明",
        "pitch_guidance": None if f0 is None else bool(int(f0)),
        "version": str(version),
        "info": str(ckpt.get("info", "")),
        "parameters": sum(_numel(t) for t in weights.values()),
        "tensors": len(weights),
        "dtypes": dtypes,
        "speakers": int(emb.shape[0]) if emb is not None and getattr(emb, "shape", None) else None,
        "config": list(ckpt.get("config", [])) if isinstance(ckpt.get("config"), (list, tuple)) else None,
    }


def read_metadata(path: Path) -> dict:
    return describe_checkpoint(load_checkpoint(path))


def format_metadata(meta: dict) -> str:
    if not meta.get("is_rvc_inference_model"):
        return f"形式: {meta['kind']}"
    f0 = meta["pitch_guidance"]
    lines = [
        f"形式: {meta['kind']}",
        f"RVC バージョン: {meta['version']}",
        f"サンプルレート: {meta['sample_rate']}",
        "ピッチ対応 (f0): " + ("あり" if f0 else "なし（Pitch 設定は効きません）" if f0 is not None else "不明"),
        f"パラメータ数: {meta['parameters']:,}（{meta['tensors']} 個のテンソル, {', '.join(meta['dtypes'])}）",
    ]
    if meta.get("speakers"):
        lines.append(f"話者数: {meta['speakers']}")
    if meta.get("info"):
        lines.append(f"情報: {meta['info']}")
    return "\n".join(lines)


def check_merge_compatible(a: dict, b: dict) -> list[str]:
    """Return human-readable reasons the two checkpoints cannot be blended (empty = OK)."""
    problems = []
    for label, ck in (("A", a), ("B", b)):
        if "weight" not in ck:
            problems.append(f"モデル{label}は RVC 推論用モデルではありません。")
    if problems:
        return problems
    for key, name in (("version", "RVC バージョン"), ("sr", "サンプルレート"), ("f0", "ピッチ対応 (f0)")):
        va, vb = a.get(key, "v1" if key == "version" else None), b.get(key, "v1" if key == "version" else None)
        if str(va) != str(vb):
            problems.append(f"{name}が違います（A: {va} / B: {vb}）。")
    wa, wb = a["weight"], b["weight"]
    missing = sorted(set(wa) ^ set(wb))
    if missing:
        problems.append(f"モデルの構造が違います（片方にしかない重み: {len(missing)} 個, 例: {missing[0]}）。")
    else:
        for k in wa:
            if tuple(wa[k].shape) != tuple(wb[k].shape):
                problems.append(f"重み {k} の形が違います（A: {tuple(wa[k].shape)} / B: {tuple(wb[k].shape)}）。")
                break
    return problems


def blend_checkpoints(a: dict, b: dict, ratio_a: float, label_a: str = "A", label_b: str = "B") -> dict:
    """Weighted average: ratio_a × A + (1 − ratio_a) × B. A's dtype and metadata are kept."""
    if not 0.0 <= ratio_a <= 1.0:
        raise ModelToolError("ブレンド比率は 0〜100% で指定してください。")
    problems = check_merge_compatible(a, b)
    if problems:
        raise ModelToolError("この2つのモデルはブレンドできません:\n" + "\n".join(f"・{p}" for p in problems))
    merged = OrderedDict()
    for k, ta in a["weight"].items():
        tb = b["weight"][k]
        mixed = ta.float() * ratio_a + tb.float() * (1.0 - ratio_a)
        merged[k] = mixed.to(ta.dtype)
    out = {key: value for key, value in a.items() if key != "weight"}
    out["weight"] = merged
    pct = round(ratio_a * 100)
    out["info"] = f"VoiceCraft blend: {label_a} {pct}% + {label_b} {100 - pct}%"
    return out


def save_checkpoint(ckpt: dict, dest: Path) -> Path:
    torch = _torch()
    dest = Path(dest)
    if dest.exists():
        raise ModelToolError(f"{dest.name} は既にあります。")
    tmp = dest.with_name(f".{dest.name}.tmp")
    try:
        torch.save(ckpt, str(tmp))
        tmp.replace(dest)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    return dest


def blend_model_files(path_a: Path, path_b: Path, ratio_a: float, dest: Path, progress: Progress = None,
                      label_a: str = "A", label_b: str = "B") -> dict:
    _say(progress, "モデルAを読み込み中…")
    a = load_checkpoint(path_a)
    _say(progress, "モデルBを読み込み中…")
    b = load_checkpoint(path_b)
    _say(progress, "ブレンド中…")
    merged = blend_checkpoints(a, b, ratio_a, label_a, label_b)
    _say(progress, "保存中…")
    save_checkpoint(merged, dest)
    return describe_checkpoint(merged)


# ====================================================================== .index

def read_index_info(path: Path) -> dict:
    faiss = _faiss()
    index = faiss.read_index(str(path))
    info = {"vectors": int(index.ntotal), "dimension": int(index.d), "type": type(index).__name__}
    try:
        ivf = faiss.extract_index_ivf(index)
        info["ivf_lists"] = int(ivf.nlist)
    except Exception:  # noqa: BLE001
        pass
    return info


def ivf_list_count(n_vectors: int) -> int:
    """Same rule RVC uses when it builds an index."""
    return max(1, min(int(16 * math.sqrt(n_vectors)), n_vectors // 39))


def shrink_index(src: Path, dest: Path, target_vectors: int = 10000, progress: Progress = None,
                 seed: int = 1234) -> dict:
    """Reduce an RVC .index to ``target_vectors`` representative vectors (k-means centroids)."""
    faiss = _faiss()
    import numpy as np  # noqa: PLC0415

    dest = Path(dest)
    if dest.exists():
        raise ModelToolError(f"{dest.name} は既にあります。")
    if target_vectors < 100:
        raise ModelToolError("残すベクトル数は 100 以上にしてください。")
    _say(progress, "index を読み込み中…")
    index = faiss.read_index(str(src))
    n, d = int(index.ntotal), int(index.d)
    if n <= target_vectors:
        raise ModelToolError(f"この index は既に小さいです（{n:,} 個 ≤ 目標 {target_vectors:,} 個）。")
    _say(progress, f"{n:,} 個の特徴ベクトルを取り出し中…")
    try:
        faiss.extract_index_ivf(index).make_direct_map()
    except Exception:  # noqa: BLE001 - flat indexes need no direct map
        pass
    try:
        vectors = np.ascontiguousarray(index.reconstruct_n(0, n), dtype="float32")
    except Exception as exc:  # noqa: BLE001
        raise ModelToolError(f"この形式の index からはベクトルを取り出せません: {exc}") from exc
    _say(progress, f"{n:,} 個 → {target_vectors:,} 個に代表点を計算中（数分かかることがあります）…")
    kmeans = faiss.Kmeans(d, target_vectors, niter=20, seed=seed, verbose=False)
    kmeans.train(vectors)
    centroids = np.ascontiguousarray(kmeans.centroids, dtype="float32")
    _say(progress, "新しい index を作成中…")
    n_ivf = ivf_list_count(target_vectors)
    new_index = faiss.index_factory(d, f"IVF{n_ivf},Flat")
    faiss.extract_index_ivf(new_index).nprobe = 1
    new_index.train(centroids)
    for start in range(0, target_vectors, 8192):
        new_index.add(centroids[start:start + 8192])
    tmp = dest.with_name(f".{dest.name}.tmp")
    try:
        faiss.write_index(new_index, str(tmp))
        tmp.replace(dest)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    return {"before_vectors": n, "after_vectors": target_vectors, "dimension": d,
            "before_bytes": Path(src).stat().st_size, "after_bytes": dest.stat().st_size}
