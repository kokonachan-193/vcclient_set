"""Recommended VCClient settings with an explainable "おすすめ度".

Two parts:

* ``make_candidates`` — before conversion: builds several setting candidates
  (natural / balanced / model-like) from the analysed input voice and the
  model's profile, each with *estimated* scores.
* ``evaluate_output`` — after conversion: scores a recording of VCClient's
  output (model-likeness and human-likeness) and proposes concrete tweaks.

All scores are heuristic estimates from lightweight acoustic measurements.
They help choose what to try next; the final judgement is listening.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

F0_DETECTORS = ("rmvpe", "fcpe", "crepe", "harvest", "dio")
TUNING_KEYS = ("pitch", "index_rate", "protect", "rms_mix")


@dataclass
class Candidate:
    key: str
    title: str
    values: dict
    model_score: int          # 0-100, estimated
    natural_score: int        # 0-100, estimated
    reasons: list = field(default_factory=list)
    score: int = 0            # weighted おすすめ度, filled by make_candidates

    @property
    def stars(self) -> str:
        n = max(1, min(5, round(self.score / 20)))
        return "★" * n + "☆" * (5 - n)


@dataclass
class OutputEvaluation:
    model_score: int | None
    natural_score: int
    overall: int
    findings: list = field(default_factory=list)
    adjustments: dict = field(default_factory=dict)   # key -> new value
    adjustment_reasons: list = field(default_factory=list)


def _num(m: dict, key: str):
    v = m.get(key) if m else None
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def semitones(a_hz: float, b_hz: float) -> float:
    return 12.0 * math.log2(b_hz / a_hz)


def _silence_threshold(metrics: dict) -> float:
    """Between noise floor and quiet speech: noise floor + 1/3 of the gap, rounded to 5 dB."""
    noise = _num(metrics, "noise_floor_proxy_dbfs")
    p10 = _num(metrics, "speech_frame_p10_dbfs")
    if noise is None or p10 is None or p10 <= noise:
        return -60.0
    return float(_clamp(round((noise + (p10 - noise) / 3) / 5) * 5, -90, -30))


# ====================================================================== candidates

def make_candidates(metrics: dict, model_f0_hz: float | None, weight_model: float = 0.5,
                    current_pitch: float = 0.0) -> list[Candidate]:
    """Build natural / balanced / model-like candidates, sorted by おすすめ度 (best first).

    ``weight_model`` is the user's preference: 0 = 自然さ重視, 1 = モデルらしさ重視.
    """
    weight_model = _clamp(float(weight_model), 0.0, 1.0)
    src_f0 = _num(metrics, "f0_median_hz")
    snr = _num(metrics, "snr_proxy_db")
    conf = _num(metrics, "pitch_confidence_mean")
    peak = _num(metrics, "speech_peak_dbfs")
    variation = _num(metrics, "f0_variation_semitones")

    # ---- shared parts
    if model_f0_hz and src_f0:
        shift = semitones(src_f0, model_f0_hz)
        pitch = float(_clamp(round(shift), -24, 24))
        pitch_known = True
        pitch_reason = f"Pitch {pitch:+.0f}: あなたの声 {src_f0:.0f} Hz → モデル {model_f0_hz:.0f} Hz"
    else:
        shift, pitch, pitch_known = 0.0, float(current_pitch), False
        pitch_reason = "Pitch: モデルの声の高さが未設定のため現在の値のまま（Model Manager で設定すると精度が上がります）"
    detector = "rmvpe"
    detector_reason = "F0検出: rmvpe（ピッチの取り違えが少なく、RVC で最も安定）"
    if conf is not None and conf < 0.35:
        detector_reason += "。入力のピッチ推定が不安定なので特におすすめ"
    silent = _silence_threshold(metrics)

    # ---- input-quality penalties applied to every candidate
    input_penalty, input_notes = 0, []
    if snr is not None and snr < 20:
        input_penalty += 15
        input_notes.append(f"雑音が多い（SNR {snr:.0f} dB）")
    if peak is not None and peak < -25:
        input_penalty += 15
        input_notes.append(f"入力が小さすぎる（ピーク {peak:.0f} dBFS）")
    if conf is not None and conf < 0.35:
        input_penalty += 5
        input_notes.append("ピッチ推定が不安定")

    def build(key, title, index_rate, protect, rms_mix, notes):
        values = {"pitch": pitch, "index_rate": round(index_rate, 2), "protect": round(protect, 2),
                  "rms_mix": round(rms_mix, 2), "f0_detector": detector, "silent_threshold_db": silent}
        # Model-likeness rises with index rate and with a known, correct pitch;
        # protect keeps more of the original consonants/breath (less model-like).
        model = 35 + index_rate * 45 - (protect - 0.33) * 40 + (15 if pitch_known else -15)
        # Naturalness rises with protect and following the speaker's own loudness
        # (low RMS mix); very high index and big pitch shifts sound more synthetic.
        natural = 65 + (protect - 0.33) * 60 - max(0.0, index_rate - 0.6) * 50 + (0.25 - rms_mix) * 30
        natural -= max(0.0, abs(shift) - 7) * 1.5
        if variation is not None and variation < 2.5:
            natural -= 8
            notes = notes + [f"入力の抑揚が小さい（{variation:.1f} 半音）ので、変換後も平坦に聞こえやすい"]
        model -= input_penalty
        natural -= input_penalty
        return Candidate(key, title, values, int(_clamp(round(model), 0, 100)),
                         int(_clamp(round(natural), 0, 100)), [pitch_reason, *notes, detector_reason])

    hi_index = 0.80 if (snr is None or snr >= 30) else 0.70
    candidates = [
        build("natural", "自然さ重視", 0.50, 0.45, 0.15,
              ["Index 0.50 / Protect 0.45: 子音・息づかいなど本人の話し方を多めに残す",
               "RMS Mix 0.15: 声の強弱を入力にほぼ合わせ、人が話している抑揚を保つ"]),
        build("balanced", "バランス", 0.65, 0.36 if (conf is not None and conf < 0.5) else 0.33, 0.25,
              ["Index 0.65 / Protect 0.33〜0.36: モデルの声質と話し方の自然さの中間",
               "RMS Mix 0.25: 標準"]),
        build("model", "モデルらしさ重視", hi_index, 0.25, 0.35,
              [f"Index {hi_index:.2f} / Protect 0.25: モデルの声質を強く出す（滑舌や息の音が少し崩れやすい）",
               "RMS Mix 0.35: 音量の揺れをモデル寄りにならす"]),
    ]
    for c in candidates:
        if input_notes:
            c.reasons.append("入力の状態で点数を下げています: " + "、".join(input_notes))
        c.score = int(round(c.model_score * weight_model + c.natural_score * (1 - weight_model)))
    return sorted(candidates, key=lambda c: c.score, reverse=True)


# ====================================================================== output evaluation

def evaluate_output(output: dict, model_f0_hz: float | None, current: dict,
                    input_metrics: dict | None = None, weight_model: float = 0.5) -> OutputEvaluation:
    """Score a recording of the converted voice and propose concrete adjustments."""
    findings: list[str] = []
    adj: dict = {}
    why: list[str] = []
    cur = {k: float(current.get(k, d)) for k, d in
           (("pitch", 0.0), ("index_rate", 0.65), ("protect", 0.33), ("rms_mix", 0.25))}

    out_f0 = _num(output, "f0_median_hz")
    conf = _num(output, "pitch_confidence_mean")
    variation = _num(output, "f0_variation_semitones")
    f0_std, f0_med = _num(output, "f0_std_hz"), out_f0
    flatness = _num(output, "spectral_flatness")
    clipping = _num(output, "clipping_percent")
    high = _num(output, "band_high_5000_12000_ratio")
    peak = _num(output, "speech_peak_dbfs")

    # ---- model-likeness: is the converted pitch where the model's voice is?
    model_score = None
    if model_f0_hz and out_f0:
        diff = semitones(model_f0_hz, out_f0)
        model_score = int(_clamp(round(100 - abs(diff) * 15), 0, 100))
        findings.append(f"変換後の声の高さ {out_f0:.0f} Hz（モデル {model_f0_hz:.0f} Hz との差 {diff:+.1f} 半音）")
        if abs(diff) >= 1.5:
            new_pitch = _clamp(round(cur["pitch"] - diff), -24, 24)
            adj["pitch"] = float(new_pitch)
            why.append(f"Pitch {cur['pitch']:+.0f} → {new_pitch:+.0f}: 変換後の声がモデルより"
                       f"{'高い' if diff > 0 else '低い'}ため")
    else:
        findings.append("モデルの声の高さが未設定のため、モデルらしさは採点していません")

    # ---- naturalness (human-likeness)
    natural = 100.0
    if peak is not None and peak < -35:
        findings.append(f"録音された変換音声が小さすぎます（ピーク {peak:.0f} dBFS）。正しい録音デバイスか確認してください")
        natural -= 20
    if variation is not None:
        if variation < 2.0:
            natural -= 25
            findings.append(f"抑揚が小さく平坦（{variation:.1f} 半音）→ ロボットっぽく聞こえやすい")
            adj.setdefault("rms_mix", round(_clamp(cur["rms_mix"] - 0.1, 0, 1), 2))
            why.append("RMS Mix を下げる: 入力の声の強弱をもっと反映させて平坦さを減らす")
        elif variation > 12:
            natural -= 15
            findings.append(f"ピッチの揺れが大きすぎる（{variation:.1f} 半音）→ 声が裏返ったように聞こえる可能性")
    if f0_med and f0_std is not None and f0_std / f0_med > 0.45:
        natural -= 15
        findings.append(f"ピッチが飛ぶ箇所がある（標準偏差 {f0_std:.0f} Hz）→ F0検出を rmvpe にすると改善しやすい")
        adj["f0_detector"] = "rmvpe"
        adj.setdefault("protect", round(_clamp(cur["protect"] + 0.05, 0, 0.5), 2))
        why.append("F0検出 rmvpe・Protect を上げる: ピッチの取り違えと声の裏返りを抑える")
    if conf is not None and conf < 0.4:
        natural -= 10
        findings.append(f"声の周期性が弱い（{conf:.2f}）→ かすれ・ノイズっぽさが出ている可能性")
    if flatness is not None and flatness > 0.08:
        natural -= 20
        findings.append(f"ノイズ成分が多い（スペクトル平坦度 {flatness:.3f}）→ 金属的・ザラついた音の可能性")
        adj["index_rate"] = round(_clamp(cur["index_rate"] - 0.1, 0, 1), 2)
        adj["protect"] = round(_clamp(max(adj.get("protect", 0), cur["protect"] + 0.05), 0, 0.5), 2)
        why.append("Index Rate を下げ Protect を上げる: 金属音・ザラつきを抑える")
    if high is not None and high > 0.2:
        natural -= 10
        findings.append(f"高域（5〜12kHz）が強い（{high:.2f}）→ シャリシャリした音の可能性")
    if clipping is not None and clipping > 0.1:
        natural -= 15
        findings.append(f"音割れ（{clipping:.2f}%）→ VCClient の出力音量か録音レベルを下げてください")
    natural_score = int(_clamp(round(natural), 0, 100))

    # ---- if it already sounds natural but not model-like, push toward the model
    if model_score is not None and natural_score >= 75 and model_score >= 70 and "index_rate" not in adj \
            and cur["index_rate"] < 0.8 and weight_model >= 0.5:
        adj["index_rate"] = round(_clamp(cur["index_rate"] + 0.1, 0, 1), 2)
        why.append("Index Rate を上げる: 自然さに余裕があるので、モデルの声質をもう少し強める")

    if input_metrics and out_f0 and _num(input_metrics, "f0_median_hz"):
        expected = _num(input_metrics, "f0_median_hz") * 2 ** (cur["pitch"] / 12)
        if abs(semitones(expected, out_f0)) > 3:
            findings.append(f"Pitch {cur['pitch']:+.0f} なら約 {expected:.0f} Hz になるはずが {out_f0:.0f} Hz でした。"
                            "VCClient 側の Pitch（Tune）が VoiceCraft と同じ値か確認してください")

    if model_score is None:
        overall = natural_score
    else:
        overall = int(round(model_score * weight_model + natural_score * (1 - weight_model)))
    if not adj:
        why.append("大きな問題は見つかりませんでした。今の設定で聞き比べてください")
    return OutputEvaluation(model_score, natural_score, overall, findings, adj, why)
