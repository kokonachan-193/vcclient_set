from __future__ import annotations

import numpy as np
from scipy.signal import welch


def _db(value: float) -> float:
    return float(20.0 * np.log10(max(float(value), 1e-10)))


def _frames(x: np.ndarray, size: int, hop: int) -> np.ndarray:
    if x.size < size:
        x = np.pad(x, (0, size - x.size))
    count = 1 + (x.size - size) // hop
    shape = (count, size)
    strides = (x.strides[0] * hop, x.strides[0])
    return np.lib.stride_tricks.as_strided(x, shape=shape, strides=strides).copy()


def _pitch_track(frames: np.ndarray, sample_rate: int,
                 min_f0: float = 65.0, max_f0: float = 420.0) -> tuple[list[float], list[float]]:
    """FFT autocorrelation F0 estimate; confidence is a periodicity proxy, not a voice score."""
    pitches: list[float] = []
    confidences: list[float] = []
    frame_len = frames.shape[1]
    min_lag = max(1, int(sample_rate / max_f0))
    max_lag = min(frame_len - 2, int(sample_rate / min_f0))
    window = np.hanning(frame_len).astype(np.float32)
    n_fft = 1 << (2 * frame_len - 1).bit_length()

    for frame in frames:
        y = (frame - np.mean(frame)) * window
        if float(np.sqrt(np.mean(y * y))) < 1e-5:
            continue
        spectrum = np.fft.rfft(y, n=n_fft)
        corr = np.fft.irfft(spectrum * np.conjugate(spectrum), n=n_fft)[:frame_len]
        if corr[0] <= 1e-12:
            continue
        corr /= corr[0]
        segment = corr[min_lag:max_lag + 1]
        if segment.size == 0:
            continue
        index = int(np.argmax(segment)) + min_lag
        confidence = float(corr[index])
        if confidence < 0.28:
            continue
        offset = 0.0
        if 1 <= index < len(corr) - 1:
            a, b, c = corr[index - 1:index + 2]
            denom = a - 2.0 * b + c
            if abs(denom) > 1e-12:
                offset = float(np.clip(0.5 * (a - c) / denom, -0.5, 0.5))
        f0 = sample_rate / (index + offset)
        if min_f0 <= f0 <= max_f0:
            pitches.append(float(f0))
            confidences.append(confidence)
    return pitches, confidences


def analyze(samples: np.ndarray, sample_rate: int) -> dict:
    """Speech-oriented acoustic analysis. All heuristic metrics are explicitly labeled as proxies."""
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

    frame_size = max(int(sample_rate * 0.032), 1)
    hop = max(int(sample_rate * 0.010), 1)
    frames = _frames(x, frame_size, hop)
    frame_rms = np.sqrt(np.mean(frames.astype(np.float64) ** 2, axis=1))
    upper = float(np.percentile(frame_rms, 95))
    # Floor is intentionally low for quiet microphones; use both an absolute and adaptive gate.
    threshold = max(0.0008, upper * 0.10)
    speech_mask = frame_rms >= threshold
    speech_frames = frames[speech_mask]
    nonspeech_rms = frame_rms[~speech_mask]
    speech_rms_values = frame_rms[speech_mask]
    speech_ratio = float(np.mean(speech_mask)) if speech_mask.size else 0.0

    if speech_frames.size:
        speech_rms = float(np.sqrt(np.mean(speech_frames.astype(np.float64) ** 2)))
        speech_peak = float(np.max(np.abs(speech_frames)))
        p10, p50, p90 = (float(v) for v in np.percentile(speech_rms_values, [10, 50, 90]))
        dynamic_range = _db(p90) - _db(p10) if p10 > 0 else 0.0
        speech_zcr = float(np.mean(np.abs(np.diff(np.signbit(speech_frames), axis=1))))
        pitch_frames = speech_frames[::2]  # 20 ms hop for faster, less redundant pitch tracking.
        pitches, confidences = _pitch_track(pitch_frames, sample_rate)
    else:
        speech_rms = speech_peak = p10 = p50 = p90 = dynamic_range = speech_zcr = 0.0
        pitches, confidences = [], []

    noise_floor = float(np.median(nonspeech_rms)) if nonspeech_rms.size else 0.0
    snr_proxy = _db(speech_rms) - _db(noise_floor) if speech_rms > 0 and noise_floor > 0 else None

    spectrum_source = speech_frames.reshape(-1) if speech_frames.size else x
    freqs, power = welch(spectrum_source, fs=sample_rate,
                         nperseg=min(4096, max(256, spectrum_source.size)))
    total_power = float(np.sum(power)) + 1e-12
    centroid = float(np.sum(freqs * power) / total_power)
    cumulative = np.cumsum(power)
    rolloff_idx = int(np.searchsorted(cumulative, cumulative[-1] * 0.85)) if cumulative.size else 0
    rolloff = float(freqs[min(rolloff_idx, len(freqs) - 1)]) if len(freqs) else 0.0
    bandwidth = float(np.sqrt(np.sum(((freqs - centroid) ** 2) * power) / total_power))
    flatness = float(np.exp(np.mean(np.log(power + 1e-12))) / (np.mean(power) + 1e-12))

    def band_ratio(low: float, high: float) -> float:
        mask = (freqs >= low) & (freqs < min(high, sample_rate / 2))
        return float(np.sum(power[mask]) / total_power) if np.any(mask) else 0.0

    pitch = np.asarray(pitches, dtype=np.float64)
    if pitch.size:
        f0_median = float(np.median(pitch))
        f0_p10, f0_p90 = (float(v) for v in np.percentile(pitch, [10, 90]))
        f0_std = float(np.std(pitch))
        f0_range_semitones = float(12.0 * np.log2(max(f0_p90, 1e-6) / max(f0_p10, 1e-6)))
        f0_variation_semitones = float(np.std(12.0 * np.log2(pitch / f0_median)))
    else:
        f0_median = f0_p10 = f0_p90 = f0_std = f0_range_semitones = f0_variation_semitones = 0.0

    voiced_percent = float(pitch.size / max(1, int(np.sum(speech_mask[::2]))) * 100.0)
    return {
        "duration_s": float(duration),
        "sample_rate_hz": int(sample_rate),
        "overall_rms_dbfs": _db(rms),
        "overall_peak_dbfs": _db(peak),
        "speech_rms_dbfs": _db(speech_rms),
        "speech_peak_dbfs": _db(speech_peak),
        "clipping_percent": clipping * 100.0,
        "speech_activity_percent": speech_ratio * 100.0,
        "silence_percent": (1.0 - speech_ratio) * 100.0,
        "vad_threshold_dbfs": _db(threshold),
        "speech_frame_p10_dbfs": _db(p10),
        "speech_frame_p50_dbfs": _db(p50),
        "speech_frame_p90_dbfs": _db(p90),
        "speech_dynamic_range_db": float(dynamic_range),
        "noise_floor_proxy_dbfs": _db(noise_floor),
        "snr_proxy_db": float(snr_proxy) if snr_proxy is not None else None,
        "f0_median_hz": f0_median,
        "f0_p10_hz": f0_p10,
        "f0_p90_hz": f0_p90,
        "f0_std_hz": f0_std,
        "f0_range_semitones": f0_range_semitones,
        "f0_variation_semitones": f0_variation_semitones,
        "voiced_frame_percent": min(100.0, voiced_percent),
        "pitch_confidence_mean": float(np.mean(confidences)) if confidences else 0.0,
        "spectral_centroid_hz": centroid,
        "spectral_rolloff_85_hz": rolloff,
        "spectral_bandwidth_hz": bandwidth,
        "spectral_flatness": flatness,
        "band_low_80_250_ratio": band_ratio(80, 250),
        "band_mid_250_2000_ratio": band_ratio(250, 2000),
        "band_presence_2000_5000_ratio": band_ratio(2000, 5000),
        "band_high_5000_12000_ratio": band_ratio(5000, 12000),
        "zero_crossing_rate_speech": speech_zcr,
    }


def recommendations(m: dict) -> list[str]:
    tips: list[str] = []
    if m["duration_s"] < 8:
        tips.append("録音が短めです。自然な会話を15〜30秒録ると、声域・抑揚・音量変化を評価しやすくなります。")
    if m["speech_activity_percent"] < 35:
        tips.append("発話率が低めです。冒頭・末尾の無音を減らし、一定のペースで文章を読み上げてください。")
    if m["speech_rms_dbfs"] < -32:
        tips.append("発話音量が小さめです。マイクを口元から10〜20cmに置き、OS入力ゲインを少しずつ上げてください。")
    elif m["speech_rms_dbfs"] > -12:
        tips.append("発話音量が大きめです。入力ゲインを下げ、ピークに余裕を残してください。")
    if m["clipping_percent"] > 0.05:
        tips.append("クリッピングを検出しました。入力ゲインを下げてください。")
    if m["speech_dynamic_range_db"] > 18:
        tips.append("発話音量の幅が大きめです。マイク距離を固定し、ささやき声と大声を避けて再測定してください。")
    if m["snr_proxy_db"] is not None and m["snr_proxy_db"] < 18:
        tips.append("無音区間にもノイズが残っている可能性があります。ファン・空調から離れ、マイクの指向性と入力ゲインを確認してください。")
    if m["f0_median_hz"] == 0:
        tips.append("基本周波数を推定できませんでした。母音を含む文章を、ノイズの少ない環境で録音してください。")
    elif m["voiced_frame_percent"] < 25:
        tips.append("有声音の推定率が低めです。入力レベルとマイク位置を確認してください。")
    if m["pitch_confidence_mean"] and m["pitch_confidence_mean"] < 0.4:
        tips.append("ピッチ推定の信頼度が低めです。環境ノイズを減らし、息が安定した普通の声で録音してください。")
    if m["spectral_flatness"] > 0.5:
        tips.append("スペクトルがノイズ状に広がっています。環境音やマイクの風切り音が混ざっていないか確認してください。")
    if not tips:
        tips.append("録音品質は概ね良好です。同じ文章をRVC変換前後で録音し、A/B比較に進めます。")
    tips.append("SNR・スペクトル・ピッチは簡易推定値です。マイクや部屋の特性にも左右され、声の良し悪しを直接示すものではありません。")
    return tips
