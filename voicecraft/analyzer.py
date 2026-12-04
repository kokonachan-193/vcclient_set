from __future__ import annotations

import numpy as np
from scipy.signal import welch


def analyze(samples: np.ndarray, sample_rate: int) -> dict:
    """Compute objective input-acoustic indicators; this is not a voice identity or naturalness classifier."""
    x = np.asarray(samples, dtype=np.float32).reshape(-1)
    if x.size == 0:
        raise ValueError("録音データがありません")
    if sample_rate <= 0:
        raise ValueError("サンプルレートが不正です")

    rms = float(np.sqrt(np.mean(x.astype(np.float64) ** 2)))
    peak = float(np.max(np.abs(x)))
    frequencies, power = welch(x - np.mean(x), fs=sample_rate, nperseg=min(4096, x.size))
    centroid = float(np.sum(frequencies * power) / max(float(np.sum(power)), 1e-12))
    clipping = float(np.mean(np.abs(x) >= 0.999))
    zcr = float(np.mean(np.abs(np.diff(np.signbit(x))))) if x.size > 1 else 0.0

    # Frame-energy spread is useful as a rough dynamics indicator, not an SNR estimate.
    frame_len = max(1, int(sample_rate * 0.02))
    usable = x[: (x.size // frame_len) * frame_len]
    if usable.size:
        frame_rms = np.sqrt(np.mean(usable.reshape(-1, frame_len) ** 2, axis=1) + 1e-12)
        p10, p50, p90 = (float(v) for v in np.percentile(frame_rms, [10, 50, 90]))
    else:
        p10 = p50 = p90 = 0.0

    return {
        "duration_s": x.size / sample_rate,
        "sample_rate_hz": sample_rate,
        "rms_dbfs": 20.0 * np.log10(max(rms, 1e-8)),
        "peak_dbfs": 20.0 * np.log10(max(peak, 1e-8)),
        "clipping_percent": clipping * 100.0,
        "spectral_centroid_hz": centroid,
        "zero_crossing_rate": zcr,
        "frame_rms_p10": p10,
        "frame_rms_p50": p50,
        "frame_rms_p90": p90,
    }


def recommendations(metrics: dict) -> list[str]:
    tips = []
    if metrics["clipping_percent"] > 0.1:
        tips.append("波形のクリッピングを検出しました。マイク入力ゲインを下げてください。")
    if metrics["rms_dbfs"] < -35:
        tips.append("入力レベルが低めです。マイクとの距離とOS側入力ゲインを確認してください。")
    elif metrics["rms_dbfs"] > -10:
        tips.append("入力レベルが高めです。ピークに余裕ができるようゲインを下げてください。")
    if metrics["frame_rms_p90"] > max(metrics["frame_rms_p10"] * 12, 0.01):
        tips.append("発話音量のばらつきが大きめです。マイク距離を一定にして録音してみてください。")
    if not tips:
        tips.append("入力レベルは概ね良好です。変換後音声とのA/B試聴に進めます。")
    tips.append("これらは音響上の目安です。自然さは変換後音声を同じ音量で聴き比べて判断してください。")
    return tips
