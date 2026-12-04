from __future__ import annotations

import numpy as np
from scipy.signal import welch


def _db(value: float) -> float:
    return float(20.0 * np.log10(max(float(value), 1e-10)))


def _frame_signal(x: np.ndarray, frame: int, hop: int) -> np.ndarray:
    if x.size < frame:
        x = np.pad(x, (0, frame - x.size))
    count = 1 + max(0, (x.size - frame) // hop)
    shape = (count, frame)
    strides = (x.strides[0] * hop, x.strides[0])
    return np.lib.stride_tricks.as_strided(x, shape=shape, strides=strides).copy()


def _pitch_track(frames: np.ndarray, sample_rate: int,
                 min_f0: float = 65.0, max_f0: float = 420.0) -> tuple[list[float], list[float]]:
    """Autocorrelation F0 estimator for voiced speech frames; intentionally conservative."""
    pitches: list[float] = []
    confidences: list[float] = []
    min_lag = max(1, int(sample_rate / max_f0))
    max_lag = min(frames.shape[1] - 2, int(sample_rate / min_f0))
    window = np.hanning(frames.shape[1]).astype(np.float32)
    for frame in frames:
        y = (frame - np.mean(frame)) * window
        energy = float(np.sqrt(np.mean(y * y)))
        if energy < 1e-5:
            continue
        corr = np.correlate(y, y, mode="full")[len(y) - 1:]
        if corr[0] <= 1e-12:
            continue
        corr = corr / corr[0]
        segment = corr[min_lag:max_lag + 1]
        if segment.size == 0:
            continue
        index = int(np.argmax(segment)) + min_lag
        confidence = float(corr[index])
        if confidence < 0.30:
            continue
        # Parabolic interpolation reduces integer-lag quantization.
        if 1 <= index < len(corr) - 1:
            a, b, c = corr[index - 1:index + 2]
            denom = a - 2.0 * b + c
            offset = 0.5 * (a - c) / denom if abs(denom) > 1e-12 else 0.0
        else:
            offset = 0.0
        f0 = sample_rate / (index + float(np.clip(offset, -0.5, 0.5)))
        if min_f0 <= f0 <= max_f0:
            pitches.append(float(f0))
            confidences.append(confidence)
    return pitches, confidences


def analyze(samples: np.ndarray, sample_rate: int) -> dict:
    """Detailed speech-oriented acoustic analysis. Metrics are indicators, not a naturalness score."""
    x = np.asarray(samples, dtype=np.float32).reshape(-1)
    if x.size == 0:
        raise ValueError("録音データがありません")
    if sample_rate < 8000:
        raise ValueError("サンプルレートは8kHz以上にしてください")
    x = np.nan_to_num(x, nan=0.0, posinf=0.0, neginf=0.0)
    x = np.clip(x, -1.0, 1.0)
    duration = x.size / sample_rate
    peak = float(np.max(np.abs(x)))
    rms = float(np.sqrt(np.mean(x.astype(np.float64) ** 2)))
    clipping = float(np.mean(np.abs(x) >= 0.999))
    frame_size = max( int(sample_rate * 0.030), 1)
    hop = max(int(sample_rate * 0.010), 1)
    frames = _frame_signal(x, frame_size, hop)
    frame_rms = np.sqrt(np.mean(frames.astype(np.float64) ** 2, axis=1))
    frame_db = np.asarray([_db(v) for v in frame_rms])

    # Simple adaptive VAD: speech frames must exceed both an absolute floor and
    # a fraction of the recording's robust upper-level estimate.
    upper = float(np.percentile(frame_rms, 95))
    threshold = max(0.0015, upper * 0.075)
    speech_mask = frame_rms >= threshold
    speech_frames = frames[speech_mask]
    speech_rms = frame_rms[speech_mask]
    speech_ratio = float(np.mean(speech_mask)) if speech_mask.size else 0.0
    silence_ratio = 1.0 - speech_ratio

    if speech_frames.size:
        speech_p10, speech_p50, speech_p90 = (
            float(v) for v in np.percentile(speech_rms, [10, 50, 90])
        )
        speech_rms_db = _db(float(np.sqrt(np.mean(speech_frames.astype(np.float64) ** 2))))
        speech_peak = float(np.max(np.abs(speech_frames)))
        speech_zcr = float(np.mean(np.abs(np.diff(np.signbit(speech_frames), axis=1))))
        flat_frames = speech_frames - np.mean(speech_frames, axis=1, keepdims=True)
        pitches, pitch_conf = _pitch_track(flat_frames, sample_rate)
    else:
        speech_p10 = speech_p50 = speech_p90 = 0.0
        speech_rms_db = -200.0
        speech_peak = 0.0
        speech_zcr = 0.0
        pitches, pitch_conf = [], []

    # Spectrum over speech frames only, avoiding long silences biasing the result.
    spectrum_source = speech_frames.reshape(-1) if speech_frames.size else x
    freqs, power = welch(spectrum_source, fs=sample_rate,
                         nperseg=min(4096, max(256, spectrum_source.size)))
    total_power = float(np.sum(power)) + 1e-12
    centroid = float(np.sum(freqs * power) / total_power)
    cumulative = np.cumsum(power)
    rolloff_idx = int(np.searchsorted(cumulative, cumulative[-1] * 0.85)) if cumulative.size else 0
    rolloff = float(freqs[min(rolloff_idx, len(freqs) - 1)]) if len(freqs) else 0.0
    bandwidth = float(np.sqrt(np.sum(((freqs - centroid) ** 2) * power) / total_power))
    geometric = float(np.exp(np.mean(np.log(power + 1e-12))))
    arithmetic = float(np.mean(power + 1e-12))
    flatness = geometric / arithmetic

    pitch_array = np.asarray(pitches, dtype=np.float64)
    if pitch_array.size:
        f0_median = float(np.median(pitch_array))
        f0_p10, f0_p90 = (float(v) for v in np.percentile(pitch_array, [10, 90]))
        f0_std = float(np.std(pitch_array))
        voiced_ratio = float(pitch_array.size / max(1, int(np.sum(speech_mask))))
    else:
        f0_median = f0_p10 = f0_p90 = f0_std = 0.0
        voiced_ratio = 0.0

    # Short-time level variation and rough dynamic range.
    speech_dynamic_db = _db(speech_p90) - _db(speech_p10) if speech_p10 > 0 else 0.0
    return {
        "duration_s": float(duration),
        "sample_rate_hz": int(sample_rate),
        "channels_analyzed": 1,
        "overall_rms_dbfs": _db(rms),
        "overall_peak_dbfs": _db(peak),
        "speech_rms_dbfs": float(speech_rms_db),
        "speech_peak_dbfs": _db(speech_peak),
        "clipping_percent": clipping * 100.0,
        "silence_percent": silence_ratio * 100.0,
        "speech_activity_percent": speech_ratio * 100.0,
        "vad_threshold_dbfs": _db(threshold),
        "speech_frame_rms_p10_dbfs": _db(speech_p10),
        "speech_frame_rms_p50_dbfs": _db(speech_p50),
        "speech_frame_rms_p90_dbfs": _db(speech_p90),
        "speech_dynamic_range_db": float(speech_dynamic_db),
        "f0_median_hz": f0_median,
        "f0_p10_hz": f0_p10,
        "f0_p90_hz": f0_p90,
        "f0_std_hz": f0_std,
        "voiced_frame_percent": voiced_ratio * 100.0,
        "pitch_confidence_mean": float(np.mean(pitch_conf)) if pitch_conf else 0.0,
        "spectral_centroid_hz": centroid,
        "spectral_rolloff_85_hz": rolloff,
        "spectral_bandwidth_hz": bandwidth,
        "spectral_flatness": float(flatness),
        "zero_crossing_rate_speech": speech_zcr,
    }


def recommendations(m: dict) -> list[str]:
    tips: list[str] = []
    if m["duration_s"] < 5:
        tips.append("録音が短めです。普段の会話で10〜20秒録音すると、声域や抑揚を評価しやすくなります。")
    if m["speech_activity_percent"] < 25:
        tips.append("無音区間が多いです。録音中は話し続け、冒頭と末尾の無音を短くしてください。")
    if m["speech_rms_dbfs"] < -32:
        tips.append("発話部分の音量が小さめです。マイクを口元から10〜20cm程度に置き、OS入力ゲインを少しずつ上げてください。")
    elif m["speech_rms_dbfs"] > -12:
        tips.append("発話音量が大きめです。ピークに余裕を残すため、入力ゲインを少し下げてください。")
    if m["clipping_percent"] > 0.05:
        tips.append("クリッピングがあります。入力ゲインを下げ、マイクを少し離してください。")
    if m["speech_dynamic_range_db"] > 18:
        tips.append("発話音量の差が大きめです。マイクとの距離を一定にし、一定の声量で読み上げて再測定してください。")
    if m["f0_median_hz"] == 0:
        tips.append("基本周波数を十分に推定できませんでした。環境ノイズを減らし、母音を含む文章を10秒ほど話してください。")
    elif m["voiced_frame_percent"] < 20:
        tips.append("有声音の検出率が低めです。マイク位置・ノイズ・録音レベルを確認してください。")
    if m["spectral_flatness"] > 0.45:
        tips.append("ノイズ成分が多い可能性があります。ファン音や空調音から離れて録音してください。")
    if not tips:
        tips.append("入力品質は概ね良好です。次は同じ文章を変換前後で録音し、A/B比較しましょう。")
    tips.append("F0やスペクトルは音響指標です。声の魅力・人間らしさを単一スコアで判定するものではありません。")
    return tips
