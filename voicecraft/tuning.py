"""Derive RVC tuning suggestions from a voice analysis report.

The rules are deliberately simple and explainable: each value comes with a
reason the UI can show. Measurements are lightweight estimates, so the
suggestions are starting points for A/B listening, not final answers.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

DEFAULTS = {"pitch": 0.0, "index_rate": 0.65, "protect": 0.33, "rms_mix": 0.25}
LIMITS = {"pitch": (-24.0, 24.0), "index_rate": (0.0, 1.0), "protect": (0.0, 0.5), "rms_mix": (0.0, 1.0)}


@dataclass
class TuningSuggestion:
    values: dict
    reasons: list = field(default_factory=list)   # why each value was chosen
    advice: list = field(default_factory=list)    # input/recording advice (no value change)


def _clamp(key: str, value: float) -> float:
    low, high = LIMITS[key]
    return max(low, min(high, value))


def _num(metrics: dict, key: str):
    value = metrics.get(key)
    if value is None:
        return None
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def suggest_tuning(metrics: dict, model_f0_hz: float | None = None,
                   current_pitch: float | None = None) -> TuningSuggestion:
    values = dict(DEFAULTS)
    reasons: list[str] = []
    advice: list[str] = []

    # ---- Pitch: semitone distance from the speaker's F0 to the model's F0
    src_f0 = _num(metrics, "f0_median_hz")
    if model_f0_hz and model_f0_hz > 0 and src_f0 and src_f0 > 0:
        semis = 12.0 * math.log2(model_f0_hz / src_f0)
        values["pitch"] = _clamp("pitch", float(round(semis)))
        reasons.append(f"Pitch {values['pitch']:+.0f}: 声の高さ {src_f0:.1f} Hz → モデル {model_f0_hz:.1f} Hz "
                       f"（{semis:+.1f} 半音を整数に丸めました）")
    else:
        values["pitch"] = float(current_pitch if current_pitch is not None else DEFAULTS["pitch"])
        if not src_f0:
            reasons.append("Pitch: 声の高さ（F0）を測定できなかったため変更していません")
        else:
            reasons.append(f"Pitch: 「モデルの声の高さ」が未設定のため変更していません"
                           f"（あなたの声の高さは {src_f0:.1f} Hz）")

    # ---- Protect: unstable pitch tracking → protect consonants/breaths more
    conf = _num(metrics, "pitch_confidence_mean")
    protect = DEFAULTS["protect"]
    notes = []
    if conf is not None and conf < 0.35:
        protect = 0.40
        notes.append(f"周期性の信頼度が低い（{conf:.3f}）")
    elif conf is not None and conf < 0.5:
        protect = 0.36
        notes.append(f"周期性の信頼度がやや低い（{conf:.3f}）")
    f0_std = _num(metrics, "f0_std_hz")
    if src_f0 and f0_std is not None and f0_std / src_f0 > 0.4:
        protect += 0.02
        notes.append(f"F0のばらつきが大きい（標準偏差 {f0_std:.1f} Hz）")
    values["protect"] = round(_clamp("protect", protect), 2)
    reasons.append(f"Protect {values['protect']:.2f}: " +
                   ("、".join(notes) + "ため、子音や息の音を保護する量を増やしました" if notes
                    else "ピッチの推定が安定しているため標準値です"))

    # ---- Index Rate: noisy input makes retrieval artifacts more audible
    snr = _num(metrics, "snr_proxy_db")
    if snr is None:
        values["index_rate"] = 0.60
        reasons.append("Index Rate 0.60: 無音区間がなくノイズを測れないため、やや控えめにしました")
    elif snr < 20:
        values["index_rate"] = 0.50
        reasons.append(f"Index Rate 0.50: 雑音が多め（SNR {snr:.1f} dB）なので、ノイズ由来の崩れを抑えるため下げました")
    elif snr < 30:
        values["index_rate"] = 0.60
        reasons.append(f"Index Rate 0.60: 雑音がやや多い（SNR {snr:.1f} dB）ため少し下げました")
    else:
        values["index_rate"] = 0.65
        reasons.append(f"Index Rate 0.65: 録音環境は静か（SNR {snr:.1f} dB）なので標準値です")

    # ---- RMS Mix: how much of the input loudness envelope is followed
    dr = _num(metrics, "speech_dynamic_range_db")
    if dr is not None and dr > 20:
        values["rms_mix"] = 0.40
        reasons.append(f"RMS Mix 0.40: 声の強弱の幅が大きい（{dr:.1f} dB）ので、音量の揺れを少しならします")
    elif dr is not None and dr < 8:
        values["rms_mix"] = 0.15
        reasons.append(f"RMS Mix 0.15: 声の強弱が小さい（{dr:.1f} dB）ので、抑揚を残すため入力の音量変化に寄せます")
    else:
        values["rms_mix"] = 0.25
        reasons.append("RMS Mix 0.25: 声の強弱の幅が自然な範囲" + (f"（{dr:.1f} dB）" if dr is not None else "") + "なので標準値です")

    # ---- Recording advice (does not change values)
    peak = _num(metrics, "speech_peak_dbfs")
    clipping = _num(metrics, "clipping_percent")
    if clipping is not None and clipping > 0.1:
        advice.append(f"音割れがあります（{clipping:.2f}%）。マイクの入力ゲインを下げてください。")
    elif peak is not None and peak < -8:
        advice.append(f"入力が小さめです（ピーク {peak:.1f} dBFS）。マイクの入力ゲインを約 {round(-4 - peak)} dB 上げると、"
                      "ピークが -4 dBFS 前後になります。")
    low = _num(metrics, "band_low_80_250_ratio")
    presence = _num(metrics, "band_presence_2000_5000_ratio")
    if low is not None and presence is not None and low > 0.6 and presence < 0.03:
        advice.append("低音が強く、声の明瞭さに関わる帯域（2〜5kHz）が少なめです。マイクを口から拳1つ分ほど離し、"
                      "少し横から向けると、変換後の滑舌が良くなりやすいです。")

    for key in values:
        values[key] = _clamp(key, values[key])
    return TuningSuggestion(values, reasons, advice)
