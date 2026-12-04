from __future__ import annotations

import csv
import json
import sys
from datetime import datetime
from pathlib import Path

import sounddevice as sd
import soundfile as sf
from PySide6.QtCore import QThread, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QPixmap
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog,
    QFormLayout, QHBoxLayout, QInputDialog, QSlider, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QTableWidget, QTableWidgetItem,
    QMessageBox, QPlainTextEdit, QPushButton, QTabWidget, QTextEdit, QVBoxLayout, QWidget,
)

from .analyzer import analyze, recommendations
from .audio import AudioRecorder
from . import model_tools
from . import recommend
from . import models as model_lib
from .tuning import TuningSuggestion, suggest_tuning
from .vcclient import VCClientConnector, describe_probe

ROOT = Path(__file__).resolve().parents[1]
MODELS_ROOT = ROOT / "assets" / "models"
RECORDINGS_DIR = ROOT / "recordings"
CONFIG_PATH = ROOT / "config" / "settings.json"


class ToolWorker(QThread):
    """Runs a slow model tool off the UI thread."""
    progress = Signal(str)
    succeeded = Signal(object)
    failed = Signal(str)

    def __init__(self, job, parent=None):
        super().__init__(parent)
        self.job = job

    def run(self):
        try:
            self.succeeded.emit(self.job(self.progress.emit))
        except (model_tools.ModelToolError, model_lib.ModelError, OSError) as exc:
            self.failed.emit(str(exc))
        except Exception as exc:  # noqa: BLE001 - show anything unexpected instead of crashing
            self.failed.emit(f"{type(exc).__name__}: {exc}")


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("VoiceCraft Studio")
        self.resize(1240, 850)
        self.settings = self._load_settings()
        self.recorder: AudioRecorder | None = None
        self.last_samples = None
        self.last_metrics = None
        self.last_suggestion: TuningSuggestion | None = None
        self.tabs = QTabWidget()
        self.setCentralWidget(self.tabs)
        self.tabs.addTab(self._overview_page(), "Overview")
        self.tabs.addTab(self._analyzer_page(), "Voice Analyzer")
        self.tabs.addTab(self._tuning_page(), "Voice Tuning")
        self.tabs.addTab(self._recommend_page(), "おすすめ設定")
        self.tabs.addTab(self._models_page(), "Model Manager")
        self.tabs.addTab(self._settings_page(), "Settings")
        self._seed_active_profile()
        self.statusBar().showMessage("Ready • Voice diagnostics")

    def _seed_active_profile(self):
        """First run with an existing model folder: keep the current tuning values as its profile."""
        e = self._active_model()
        if e is not None and not (e.path / model_lib.PROFILE_NAME).exists():
            self._persist_active_profile()

    def _load_settings(self) -> dict:
        defaults = {"sample_rate": 48000, "vcclient_url": "http://127.0.0.1:18888",
                    "vcclient_probe_path": "/", "pitch": 0.0, "index_rate": 0.65,
                    "protect": 0.33, "rms_mix": 0.25, "model_f0_hz": 0.0, "auto_tune": True, "active_model": "",
                    "f0_detector": "rmvpe", "silent_threshold_db": -60.0, "preference_model": 50}
        try:
            if CONFIG_PATH.exists():
                defaults.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError):
            pass
        return defaults

    def _save_settings(self) -> None:
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        CONFIG_PATH.write_text(json.dumps(self.settings, ensure_ascii=False, indent=2), encoding="utf-8")

    def _overview_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        title = QLabel("VOICECRAFT STUDIO")
        title.setStyleSheet("font-size:28px;font-weight:700;padding:12px;")
        layout.addWidget(title)
        layout.addWidget(QLabel("RVC Voice Lab • VCClient 2.x CUDA • RTX 5060"))
        row = QHBoxLayout()
        for title_text, detail in [
            ("MIC INPUT", "録音・声質・ノイズ診断"),
            ("RVC MODEL", "__ACTIVE_MODEL__"),
            ("VCCLIENT", "API仕様確認後に安全に連携"),
        ]:
            card = QLabel(f"{title_text}\n{detail}")
            if detail == "__ACTIVE_MODEL__":
                self.overview_model_card = card
            card.setAlignment(Qt.AlignmentFlag.AlignCenter)
            card.setMinimumHeight(110)
            card.setStyleSheet("background:#202c3c;border-radius:12px;padding:16px;font-size:15px;")
            row.addWidget(card)
        layout.addLayout(row)
        layout.addWidget(QLabel(
            "推奨テスト：静かな部屋でマイク距離を一定にし、普段の会話で15〜30秒録音。"
            "その後、同じ文章を007モデルで変換してA/B比較します。"
        ))
        layout.addStretch()
        return page

    def _analyzer_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        row = QHBoxLayout()
        self.device_combo = QComboBox()
        self.refresh_devices()
        refresh = QPushButton("デバイス更新")
        refresh.clicked.connect(self.refresh_devices)
        row.addWidget(QLabel("マイク"))
        row.addWidget(self.device_combo, 1)
        row.addWidget(refresh)
        self.record_button = QPushButton("● 録音開始")
        self.record_button.clicked.connect(self._toggle_recording)
        row.addWidget(self.record_button)
        layout.addLayout(row)
        actions = QHBoxLayout()
        self.save_report_button = QPushButton("診断レポートを書き出す")
        self.save_report_button.clicked.connect(self._export_report)
        self.save_report_button.setEnabled(False)
        actions.addWidget(self.save_report_button)
        self.save_wav_button = QPushButton("録音WAVを書き出す")
        self.save_wav_button.clicked.connect(self._export_wav)
        self.save_wav_button.setEnabled(False)
        actions.addWidget(self.save_wav_button)
        layout.addLayout(actions)
        self.analysis_output = QTextEdit()
        self.analysis_output.setReadOnly(True)
        self.analysis_output.setPlaceholderText("15〜30秒、普段の会話の声で録音してください。分析後に詳細レポートが表示されます。")
        layout.addWidget(self.analysis_output, 1)
        return page

    def refresh_devices(self):
        if not hasattr(self, "device_combo"):
            return
        current = self.device_combo.currentData()
        self.device_combo.clear()
        try:
            for index, device in enumerate(sd.query_devices()):
                if device["max_input_channels"] > 0:
                    self.device_combo.addItem(f'{index}: {device["name"]}', index)
        except Exception as exc:
            self.device_combo.addItem(f"取得失敗: {exc}", None)
        if current is not None:
            pos = self.device_combo.findData(current)
            if pos >= 0:
                self.device_combo.setCurrentIndex(pos)

    def _toggle_recording(self):
        if self.recorder is None:
            try:
                device = self.device_combo.currentData()
                if device is None:
                    raise RuntimeError("入力マイクが見つかりません")
                self.recorder = AudioRecorder(int(self.settings["sample_rate"]))
                self.recorder.start(device)
                self.record_button.setText("■ 録音停止・分析")
                self.statusBar().showMessage("録音中…")
            except Exception as exc:
                self.recorder = None
                QMessageBox.critical(self, "マイクエラー", str(exc))
            return
        try:
            samples = self.recorder.stop()
            self.recorder = None
            self.record_button.setText("● 録音開始")
            if samples.size < int(self.settings["sample_rate"] * 3):
                raise ValueError("録音が短すぎます。3秒以上録音してください。")
            rate = int(self.settings["sample_rate"])
            metrics = analyze(samples, rate)
            self.last_samples, self.last_metrics = samples, metrics
            self.last_suggestion = None
            if self.auto_tune_check.isChecked():
                self.last_suggestion = self._apply_suggestion(metrics)
            self.analysis_output.setPlainText(self._format_report(metrics, self.last_suggestion))
            self._update_recommend_status()
            self.save_report_button.setEnabled(True)
            self.save_wav_button.setEnabled(True)
            RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
            sf.write(RECORDINGS_DIR / "last_input.wav", samples, rate)
            self.statusBar().showMessage(
                "分析完了 • Voice Tuning に推奨値を反映しました • recordings/last_input.wav"
                if self.last_suggestion else "分析完了 • recordings/last_input.wav")
        except Exception as exc:
            self.recorder = None
            self.record_button.setText("● 録音開始")
            QMessageBox.critical(self, "分析エラー", str(exc))

    def _format_report(self, m: dict, suggestion: TuningSuggestion | None = None) -> str:
        def val(key, unit="", digits=1):
            v = m.get(key)
            return "算出不可" if v is None else f"{v:.{digits}f}{unit}"
        sections = [
            ("01 • 録音・入力レベル", [
                ("録音時間", val("duration_s", " 秒")),
                ("サンプルレート", f'{m["sample_rate_hz"]:,} Hz'),
                ("全体 RMS", val("overall_rms_dbfs", " dBFS")),
                ("全体ピーク", val("overall_peak_dbfs", " dBFS")),
                ("発話 RMS", val("speech_rms_dbfs", " dBFS")),
                ("発話ピーク", val("speech_peak_dbfs", " dBFS")),
                ("クリッピング率", val("clipping_percent", " %", 3)),
            ]),
            ("02 • 発話・無音・音量安定性", [
                ("発話率", val("speech_activity_percent", " %")),
                ("無音率", val("silence_percent", " %")),
                ("発話音量 P10 / P50 / P90",
                 f'{m["speech_frame_p10_dbfs"]:.1f} / {m["speech_frame_p50_dbfs"]:.1f} / {m["speech_frame_p90_dbfs"]:.1f} dBFS'),
                ("発話ダイナミック幅", val("speech_dynamic_range_db", " dB")),
            ]),
            ("03 • ノイズ・録音環境", [
                ("ノイズ床の参考値", val("noise_floor_proxy_dbfs", " dBFS")),
                ("SNR参考値", val("snr_proxy_db", " dB")),
                ("VADしきい値", val("vad_threshold_dbfs", " dBFS")),
            ]),
            ("04 • ピッチ・抑揚", [
                ("F0中央値", val("f0_median_hz", " Hz")),
                ("F0 10〜90%範囲", f'{m["f0_p10_hz"]:.1f}〜{m["f0_p90_hz"]:.1f} Hz'),
                ("F0標準偏差", val("f0_std_hz", " Hz")),
                ("推定音域幅", val("f0_range_semitones", " semitones")),
                ("ピッチ変動量", val("f0_variation_semitones", " semitones")),
                ("有声音フレーム率", val("voiced_frame_percent", " %")),
                ("周期性の信頼度", val("pitch_confidence_mean", "", 3)),
            ]),
            ("05 • 声の音響スペクトル", [
                ("スペクトル重心", val("spectral_centroid_hz", " Hz")),
                ("スペクトルロールオフ", val("spectral_rolloff_85_hz", " Hz")),
                ("スペクトル帯域幅", val("spectral_bandwidth_hz", " Hz")),
                ("スペクトル平坦度", val("spectral_flatness", "", 3)),
                ("低域 80〜250Hz", val("band_low_80_250_ratio", "", 3)),
                ("中域 250〜2000Hz", val("band_mid_250_2000_ratio", "", 3)),
                ("プレゼンス 2〜5kHz", val("band_presence_2000_5000_ratio", "", 3)),
                ("高域 5〜12kHz", val("band_high_5000_12000_ratio", "", 3)),
                ("ゼロ交差率", val("zero_crossing_rate_speech", "", 3)),
            ]),
        ]
        lines = ["VOICECRAFT STUDIO — DETAILED VOICE REPORT", "=" * 62]
        for title, values in sections:
            lines.extend(["", f"[ {title} ]"])
            lines.extend(f"{name:<27} {value}" for name, value in values)
        lines.extend(["", "[ 06 • 改善アドバイス ]"])
        lines.extend(f"• {tip}" for tip in recommendations(m))
        if suggestion is not None:
            v = suggestion.values
            lines.extend(["", "[ 07 • 推奨チューニング（Voice Tuning に自動反映済み） ]",
                          f"{'Pitch / semitones':<27} {v['pitch']:+.0f}",
                          f"{'Index Rate':<27} {v['index_rate']:.2f}",
                          f"{'Protect':<27} {v['protect']:.2f}",
                          f"{'RMS Mix':<27} {v['rms_mix']:.2f}", ""])
            lines.extend(f"• {r}" for r in suggestion.reasons)
            if suggestion.advice:
                lines.append("")
                lines.extend(f"• {a}" for a in suggestion.advice)
        lines.extend([
            "", "[ 測定上の注意 ]",
            "SNRは無音フレームを環境ノイズとみなす簡易参考値です。無音区間がない場合は算出できません。",
            "F0はFFT自己相関による概算。声の性別・年齢・魅力・人間らしさを判定するものではありません。",
            "帯域比・スペクトル重心はマイクや部屋の特性にも左右され、単独で良し悪しを決められません。",
        ])
        return "\n".join(lines)

    def _export_report(self):
        if self.last_metrics is None:
            return
        path, _ = QFileDialog.getSaveFileName(self, "診断レポート保存", "voice_report.json", "JSON (*.json);;CSV (*.csv);;Text (*.txt)")
        if not path:
            return
        try:
            target = Path(path)
            if target.suffix.lower() == ".csv":
                with target.open("w", newline="", encoding="utf-8-sig") as f:
                    writer = csv.writer(f)
                    writer.writerow(["metric", "value"])
                    writer.writerows(self.last_metrics.items())
            elif target.suffix.lower() == ".txt":
                target.write_text(self._format_report(self.last_metrics, self.last_suggestion), encoding="utf-8")
            else:
                target.write_text(json.dumps(self.last_metrics, ensure_ascii=False, indent=2), encoding="utf-8")
            self.statusBar().showMessage(f"レポート保存: {target}")
        except OSError as exc:
            QMessageBox.critical(self, "保存エラー", str(exc))

    def _export_wav(self):
        if self.last_samples is None:
            return
        path, _ = QFileDialog.getSaveFileName(self, "WAV保存", "voice_sample.wav", "WAV (*.wav)")
        if path:
            sf.write(path, self.last_samples, int(self.settings["sample_rate"]))

    def _tuning_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        form = QFormLayout()
        self.tuning_controls = {}
        for key, label, low, high, default, step in [
            ("pitch", "Pitch / semitones", -24, 24, 0.0, 1.0),
            ("index_rate", "Index Rate", 0, 1, 0.65, 0.01),
            ("protect", "Protect", 0, 0.5, 0.33, 0.01),
            ("rms_mix", "RMS Mix", 0, 1, 0.25, 0.01),
        ]:
            control = QDoubleSpinBox()
            control.setRange(low, high)
            control.setDecimals(2)
            control.setSingleStep(step)
            control.setValue(float(self.settings.get(key, default)))
            self.tuning_controls[key] = control
            form.addRow(label, control)
        self.f0_detector_combo = QComboBox()
        self.f0_detector_combo.addItems(list(recommend.F0_DETECTORS))
        self.f0_detector_combo.setCurrentText(str(self.settings.get("f0_detector", "rmvpe")))
        form.addRow("F0検出 (F0 Det)", self.f0_detector_combo)
        self.silent_control = QDoubleSpinBox()
        self.silent_control.setRange(-100, 0)
        self.silent_control.setDecimals(0)
        self.silent_control.setSingleStep(5)
        self.silent_control.setSuffix(" dB")
        self.silent_control.setValue(float(self.settings.get("silent_threshold_db", -60.0)))
        form.addRow("無音しきい値", self.silent_control)
        self.model_f0_control = QDoubleSpinBox()
        self.model_f0_control.setRange(0, 1000)
        self.model_f0_control.setDecimals(1)
        self.model_f0_control.setSingleStep(1.0)
        self.model_f0_control.setSuffix(" Hz")
        self.model_f0_control.setSpecialValueText("未設定")
        self.model_f0_control.setValue(float(self.settings.get("model_f0_hz", 0.0)))
        form.addRow("モデルの声の高さ", self.model_f0_control)
        self.tuning_model_label = QLabel()
        layout.addWidget(self.tuning_model_label)
        layout.addLayout(form)
        layout.addWidget(QLabel("目安: 男性 110〜130 Hz / 中性的 150〜180 Hz / 女性 200〜240 Hz。"
                                "モデルの元音声を Voice Analyzer で測った F0中央値 を入れると最も正確です。"))
        self.auto_tune_check = QCheckBox("声の分析後、推奨値を自動で反映する")
        self.auto_tune_check.setChecked(bool(self.settings.get("auto_tune", True)))
        self.auto_tune_check.toggled.connect(self._toggle_auto_tune)
        layout.addWidget(self.auto_tune_check)
        buttons = QHBoxLayout()
        recalc = QPushButton("最新の分析結果から再計算")
        recalc.clicked.connect(self._recalculate_tuning)
        buttons.addWidget(recalc)
        save = QPushButton("プロファイル保存")
        save.clicked.connect(self._save_tuning)
        buttons.addWidget(save)
        layout.addLayout(buttons)
        self.tuning_reasons = QLabel("Voice Analyzer で録音・分析すると、結果に合わせて値が自動で変わり、理由がここに表示されます。")
        self.tuning_reasons.setWordWrap(True)
        self.tuning_reasons.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.tuning_reasons.setStyleSheet("background:#202c3c;border-radius:8px;padding:10px;")
        layout.addWidget(self.tuning_reasons)
        note = QLabel("現時点ではVoiceCraft内の設定プロファイルです。VCClientへの反映は、実機APIの仕様確認後に追加します。")
        note.setWordWrap(True)
        layout.addWidget(note)
        layout.addStretch()
        return page

    def _apply_suggestion(self, metrics: dict) -> TuningSuggestion:
        model_f0 = self.model_f0_control.value() or None
        suggestion = suggest_tuning(metrics, model_f0, self.tuning_controls["pitch"].value())
        for key, value in suggestion.values.items():
            self.tuning_controls[key].setValue(value)
            self.settings[key] = value
        self.settings["model_f0_hz"] = self.model_f0_control.value()
        self._save_settings()
        self._persist_active_profile()
        text = "分析結果から自動で設定しました:\n" + "\n".join(f"• {r}" for r in suggestion.reasons)
        if suggestion.advice:
            text += "\n\n録音のアドバイス:\n" + "\n".join(f"• {a}" for a in suggestion.advice)
        self.tuning_reasons.setText(text)
        return suggestion

    def _recalculate_tuning(self):
        if self.last_metrics is None:
            QMessageBox.information(self, "再計算", "先に Voice Analyzer で録音・分析してください。")
            return
        self.last_suggestion = self._apply_suggestion(self.last_metrics)
        self.analysis_output.setPlainText(self._format_report(self.last_metrics, self.last_suggestion))
        self.statusBar().showMessage("推奨値を再計算して反映しました")

    def _toggle_auto_tune(self, checked: bool):
        self.settings["auto_tune"] = bool(checked)
        self._save_settings()

    def _save_tuning(self):
        for key, control in self.tuning_controls.items():
            self.settings[key] = control.value()
        self.settings["model_f0_hz"] = self.model_f0_control.value()
        self.settings["f0_detector"] = self.f0_detector_combo.currentText()
        self.settings["silent_threshold_db"] = self.silent_control.value()
        self._save_settings()
        saved_to = self._persist_active_profile()
        QMessageBox.information(self, "保存", "プロファイルを保存しました。" +
                                (f"\nモデル「{saved_to}」の設定にも保存しました。" if saved_to else ""))

    # ------------------------------------------------------------------ おすすめ設定

    def _recommend_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        intro = QLabel("① Voice Analyzer で自分の声を分析 → ② 候補を作成して選ぶ → ③ VCClient に同じ値を設定して話す → "
                       "④ 変換後の声を録音して評価 → 提案を反映、を繰り返して詰めていきます。")
        intro.setWordWrap(True)
        layout.addWidget(intro)
        pref = QHBoxLayout()
        pref.addWidget(QLabel("自然さ重視"))
        self.preference_slider = QSlider(Qt.Orientation.Horizontal)
        self.preference_slider.setRange(0, 100)
        self.preference_slider.setValue(int(self.settings.get("preference_model", 50)))
        self.preference_slider.valueChanged.connect(self._preference_changed)
        pref.addWidget(self.preference_slider, 1)
        pref.addWidget(QLabel("モデルらしさ重視"))
        layout.addLayout(pref)
        self.recommend_status = QLabel()
        self.recommend_status.setWordWrap(True)
        layout.addWidget(self.recommend_status)
        make = QPushButton("候補を作成")
        make.clicked.connect(self._make_candidates)
        layout.addWidget(make)
        self.candidate_table = QTableWidget(0, 10)
        self.candidate_table.setHorizontalHeaderLabels(
            ["おすすめ度", "候補", "モデルらしさ", "自然さ", "Pitch", "Index", "Protect", "RMS Mix", "F0検出", "無音しきい値"])
        self.candidate_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.candidate_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.candidate_table.itemSelectionChanged.connect(self._show_candidate_reasons)
        self.candidate_table.setMaximumHeight(140)
        layout.addWidget(self.candidate_table)
        self.candidate_reasons = QLabel("候補を作成すると、ここに理由が表示されます。")
        self.candidate_reasons.setWordWrap(True)
        self.candidate_reasons.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.candidate_reasons.setStyleSheet("background:#202c3c;border-radius:8px;padding:8px;")
        layout.addWidget(self.candidate_reasons)
        apply_candidate = QPushButton("選んだ候補を Voice Tuning に反映")
        apply_candidate.clicked.connect(self._apply_candidate)
        layout.addWidget(apply_candidate)

        title = QLabel("変換後の声を評価")
        title.setStyleSheet("font-size:16px;font-weight:700;padding-top:10px;")
        layout.addWidget(title)
        hint = QLabel("VCClient の出力を録音できる入力デバイス（例: 仮想オーディオケーブルの出力側、ステレオミキサー）を選び、"
                      "VCClient で変換しながら 15〜30 秒話してください。")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        row = QHBoxLayout()
        self.output_device_combo = QComboBox()
        self._fill_input_devices(self.output_device_combo)
        row.addWidget(QLabel("録音デバイス"))
        row.addWidget(self.output_device_combo, 1)
        self.output_record_button = QPushButton("● 変換後の声を録音")
        self.output_record_button.clicked.connect(self._toggle_output_recording)
        row.addWidget(self.output_record_button)
        layout.addLayout(row)
        self.evaluation_label = QLabel("まだ評価していません。")
        self.evaluation_label.setWordWrap(True)
        self.evaluation_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.evaluation_label.setStyleSheet("background:#202c3c;border-radius:8px;padding:8px;")
        layout.addWidget(self.evaluation_label, 1)
        self.apply_evaluation_button = QPushButton("提案を Voice Tuning に反映")
        self.apply_evaluation_button.setEnabled(False)
        self.apply_evaluation_button.clicked.connect(self._apply_evaluation)
        layout.addWidget(self.apply_evaluation_button)
        note = QLabel("点数は簡単な音響測定からの推定値です。最終的には耳で聞き比べて決めてください。"
                      "VCClient への自動反映は API の仕様確認後に追加します。今は VCClient の画面で同じ値を設定してください"
                      "（Pitch = Tune、Index = Index Ratio、F0検出 = F0 Det、無音しきい値 = Silent Threshold）。")
        note.setWordWrap(True)
        layout.addWidget(note)
        self.candidates, self.output_recorder, self.last_evaluation = [], None, None
        self._update_recommend_status()
        return page

    def _fill_input_devices(self, combo):
        combo.clear()
        try:
            for index, device in enumerate(sd.query_devices()):
                if device["max_input_channels"] > 0:
                    combo.addItem(f'{index}: {device["name"]}', index)
        except Exception as exc:  # noqa: BLE001
            combo.addItem(f"取得失敗: {exc}", None)

    def _weight_model(self) -> float:
        return self.preference_slider.value() / 100.0

    def _preference_changed(self, value):
        self.settings["preference_model"] = int(value)
        self._save_settings()
        if self.candidates:
            self._make_candidates()

    def _update_recommend_status(self):
        if not hasattr(self, "recommend_status"):
            return
        e = self._active_model() if hasattr(self, "models") else None
        f0 = self.model_f0_control.value()
        model_text = (f"使用中のモデル: {e.label if e else 'なし'}（声の高さ "
                      + (f"{f0:.0f} Hz" if f0 else "未設定 → Model Manager か Voice Tuning で設定してください") + "）")
        voice = (f"入力の声: 分析済み（声の高さ {self.last_metrics['f0_median_hz']:.0f} Hz）"
                 if self.last_metrics and self.last_metrics.get("f0_median_hz") else
                 "入力の声: 未分析 → Voice Analyzer で録音・分析してください")
        self.recommend_status.setText(voice + "\n" + model_text)

    def _make_candidates(self):
        self._update_recommend_status()
        if self.last_metrics is None:
            QMessageBox.information(self, "おすすめ設定", "先に Voice Analyzer で自分の声を録音・分析してください。")
            return
        self.candidates = recommend.make_candidates(
            self.last_metrics, self.model_f0_control.value() or None, self._weight_model(),
            self.tuning_controls["pitch"].value())
        t = self.candidate_table
        t.setRowCount(len(self.candidates))
        for row, c in enumerate(self.candidates):
            v = c.values
            cells = [f"{c.stars} {c.score}", c.title, str(c.model_score), str(c.natural_score),
                     f"{v['pitch']:+.0f}", f"{v['index_rate']:.2f}", f"{v['protect']:.2f}", f"{v['rms_mix']:.2f}",
                     v["f0_detector"], f"{v['silent_threshold_db']:.0f} dB"]
            for col, text in enumerate(cells):
                t.setItem(row, col, QTableWidgetItem(text))
        t.selectRow(0)
        self._show_candidate_reasons()
        self.statusBar().showMessage("候補を作成しました（おすすめ度の高い順）")

    def _selected_candidate(self):
        rows = {i.row() for i in self.candidate_table.selectedItems()}
        if not rows or not self.candidates:
            return None
        return self.candidates[min(rows)]

    def _show_candidate_reasons(self):
        c = self._selected_candidate()
        if c is None:
            return
        self.candidate_reasons.setText(
            f"{c.title}　おすすめ度 {c.score}（モデルらしさ {c.model_score} / 自然さ {c.natural_score}、推定）\n"
            + "\n".join(f"• {r}" for r in c.reasons))

    def _apply_values_to_tuning(self, values: dict):
        for key in recommend.TUNING_KEYS:
            if key in values:
                self.tuning_controls[key].setValue(float(values[key]))
        if "f0_detector" in values:
            self.f0_detector_combo.setCurrentText(values["f0_detector"])
        if "silent_threshold_db" in values:
            self.silent_control.setValue(float(values["silent_threshold_db"]))
        for key in recommend.TUNING_KEYS:
            self.settings[key] = self.tuning_controls[key].value()
        self.settings["f0_detector"] = self.f0_detector_combo.currentText()
        self.settings["silent_threshold_db"] = self.silent_control.value()
        self._save_settings()
        self._persist_active_profile()

    def _apply_candidate(self):
        c = self._selected_candidate()
        if c is None:
            QMessageBox.information(self, "おすすめ設定", "先に「候補を作成」して、表から候補を選んでください。")
            return
        self._apply_values_to_tuning(c.values)
        v = c.values
        QMessageBox.information(self, "反映しました",
                                f"「{c.title}」を Voice Tuning に反映しました。VCClient にも同じ値を設定してください:\n\n"
                                f"Tune (Pitch): {v['pitch']:+.0f}\nIndex Ratio: {v['index_rate']:.2f}\n"
                                f"Protect: {v['protect']:.2f}\nF0 Det: {v['f0_detector']}\n"
                                f"Silent Threshold: {v['silent_threshold_db']:.0f} dB\nRMS Mix: {v['rms_mix']:.2f}")

    def _toggle_output_recording(self):
        if self.output_recorder is None:
            device = self.output_device_combo.currentData()
            if device is None:
                QMessageBox.warning(self, "録音", "録音デバイスを選んでください。")
                return
            try:
                self.output_recorder = AudioRecorder(int(self.settings["sample_rate"]))
                self.output_recorder.start(device)
            except Exception as exc:  # noqa: BLE001
                self.output_recorder = None
                QMessageBox.critical(self, "録音エラー", str(exc))
                return
            self.output_record_button.setText("■ 録音停止・評価")
            self.statusBar().showMessage("変換後の声を録音中…")
            return
        try:
            samples = self.output_recorder.stop()
            self.output_recorder = None
            self.output_record_button.setText("● 変換後の声を録音")
            rate = int(self.settings["sample_rate"])
            if samples.size < rate * 3:
                raise ValueError("録音が短すぎます。3秒以上録音してください。")
            output = analyze(samples, rate)
        except Exception as exc:  # noqa: BLE001
            self.output_recorder = None
            self.output_record_button.setText("● 変換後の声を録音")
            QMessageBox.critical(self, "評価エラー", str(exc))
            return
        current = {k: self.tuning_controls[k].value() for k in recommend.TUNING_KEYS}
        ev = recommend.evaluate_output(output, self.model_f0_control.value() or None, current,
                                       self.last_metrics, self._weight_model())
        self.last_evaluation = ev
        model = "未採点（モデルの声の高さが未設定）" if ev.model_score is None else str(ev.model_score)
        lines = [f"総合 {ev.overall}　/　モデルらしさ {model}　/　自然さ（人が話している感じ） {ev.natural_score}", "",
                 "わかったこと:"] + [f"• {f}" for f in ev.findings] + ["", "提案:"] +                 [f"• {r}" for r in ev.adjustment_reasons]
        self.evaluation_label.setText("\n".join(lines))
        self.apply_evaluation_button.setEnabled(bool(ev.adjustments))
        self.statusBar().showMessage(f"変換後の声を評価しました（総合 {ev.overall}）")

    def _apply_evaluation(self):
        if not self.last_evaluation or not self.last_evaluation.adjustments:
            return
        adj = self.last_evaluation.adjustments
        self._apply_values_to_tuning(adj)
        names = {"pitch": "Tune (Pitch)", "index_rate": "Index Ratio", "protect": "Protect", "rms_mix": "RMS Mix",
                 "f0_detector": "F0 Det", "silent_threshold_db": "Silent Threshold"}
        text = "\n".join(f"{names[k]}: {v:+.0f}" if k == "pitch" else f"{names[k]}: {v}" for k, v in adj.items())
        self.apply_evaluation_button.setEnabled(False)
        QMessageBox.information(self, "反映しました", "Voice Tuning に反映しました。VCClient でも次の値に変えて、もう一度録音・評価してください:\n\n" + text)

    # ------------------------------------------------------------------ Model Manager

    def _models_page(self):
        page = QWidget()
        outer = QHBoxLayout(page)

        left = QVBoxLayout()
        left.addWidget(QLabel("モデル一覧（★ = 使用中）"))
        self.model_list = QListWidget()
        self.model_list.currentItemChanged.connect(lambda *_: self._show_selected_model())
        left.addWidget(self.model_list, 1)
        add = QPushButton("＋ 新しいモデルを追加")
        add.clicked.connect(self._import_model)
        left.addWidget(add)
        refresh = QPushButton("一覧を更新")
        refresh.clicked.connect(lambda: self._refresh_models())
        left.addWidget(refresh)
        open_root = QPushButton("models フォルダを開く")
        open_root.clicked.connect(lambda: self._open_folder(MODELS_ROOT))
        left.addWidget(open_root)
        outer.addLayout(left, 1)

        right = QVBoxLayout()
        top = QHBoxLayout()
        self.model_image = QLabel("画像なし")
        self.model_image.setFixedSize(160, 160)
        self.model_image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.model_image.setStyleSheet("background:#202c3c;border-radius:8px;")
        top.addWidget(self.model_image)
        self.model_info = QLabel()
        self.model_info.setWordWrap(True)
        self.model_info.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        top.addWidget(self.model_info, 1)
        right.addLayout(top)

        form = QFormLayout()
        self.model_display_name = QLineEdit()
        form.addRow("表示名", self.model_display_name)
        self.model_voice_type = QComboBox()
        self.model_voice_type.setEditable(True)
        self.model_voice_type.addItems(["", "男性", "女性", "中性的", "少年", "その他"])
        form.addRow("声のタイプ", self.model_voice_type)
        self.model_profile_controls = {}
        for key, label, low, high, step, decimals, suffix in [
            ("voice_f0_hz", "モデルの声の高さ", 0, 1000, 1.0, 1, " Hz"),
            ("pitch", "Pitch / semitones", -24, 24, 1.0, 2, ""),
            ("index_rate", "Index Rate", 0, 1, 0.01, 2, ""),
            ("protect", "Protect", 0, 0.5, 0.01, 2, ""),
            ("rms_mix", "RMS Mix", 0, 1, 0.01, 2, ""),
            ("silent_threshold_db", "無音しきい値", -100, 0, 5.0, 0, " dB"),
        ]:
            control = QDoubleSpinBox()
            control.setRange(low, high)
            control.setSingleStep(step)
            control.setDecimals(decimals)
            control.setSuffix(suffix)
            if key == "voice_f0_hz":
                control.setSpecialValueText("未設定")
            self.model_profile_controls[key] = control
            form.addRow(label, control)
        self.model_f0_detector = QComboBox()
        self.model_f0_detector.addItems(list(recommend.F0_DETECTORS))
        form.addRow("F0検出", self.model_f0_detector)
        self.model_notes = QPlainTextEdit()
        self.model_notes.setPlaceholderText("メモ（入手元、ライセンス、得意な声など）")
        self.model_notes.setMaximumHeight(90)
        form.addRow("メモ", self.model_notes)
        right.addLayout(form)

        row1 = QHBoxLayout()
        for text, slot in [("設定を保存", self._save_model_profile),
                           ("このモデルを使う", self._activate_model),
                           ("Voice Tuning の値を取り込む", self._pull_tuning_into_model)]:
            b = QPushButton(text)
            b.clicked.connect(slot)
            row1.addWidget(b)
        right.addLayout(row1)
        row2 = QHBoxLayout()
        for text, slot in [(".index / 画像を差し替え", self._replace_model_file),
                           ("名前を変更", self._rename_model),
                           ("ファイルの詳細（SHA-256）", self._show_model_hashes),
                           ("フォルダを開く", lambda: self._selected_model() and self._open_folder(self._selected_model().path)),
                           ("ゴミ箱へ移動", self._archive_model)]:
            b = QPushButton(text)
            b.clicked.connect(slot)
            row2.addWidget(b)
        right.addLayout(row2)
        row3 = QHBoxLayout()
        self.tool_buttons = []
        for text, slot in [("中身の情報（.pth / .index）", self._show_model_internals),
                           ("モデルをブレンド…", self._blend_models),
                           (".index を軽量化…", self._shrink_selected_index)]:
            b = QPushButton(text)
            b.clicked.connect(slot)
            row3.addWidget(b)
            self.tool_buttons.append(b)
        right.addLayout(row3)
        self.tools_status = QLabel()
        self.tools_status.setWordWrap(True)
        right.addWidget(self.tools_status)
        self._update_tools_status()
        note = QLabel("元の .pth / .index は書き換えません。ブレンドは新しいモデルとして保存し、軽量化した .index に置き換えるときは古い方を _trash に残します。"
                      "VCClientへの読み込み（切り替え）は、実機APIの仕様確認後に追加します。")
        note.setWordWrap(True)
        right.addWidget(note)
        right.addStretch()
        outer.addLayout(right, 2)

        self._refresh_models()
        return page

    def _refresh_models(self, select: str | None = None):
        self.models = model_lib.list_models(MODELS_ROOT)
        names = [e.name for e in self.models]
        active = self.settings.get("active_model") or ""
        if active not in names:
            active = names[0] if names else ""
            self.settings["active_model"] = active
            self._save_settings()
            fallback = next((e for e in self.models if e.name == active), None)
            # Switch the tuning values to the new active model, unless it has no saved
            # profile yet (then the current values are kept and become its profile).
            if fallback is not None and (fallback.path / model_lib.PROFILE_NAME).exists():
                self._load_profile_into_tuning(fallback.profile)
        current = select or (self._selected_model().name if self._selected_model() else active)
        self.model_list.blockSignals(True)
        self.model_list.clear()
        for e in self.models:
            mark = "★ " if e.name == active else "　 "
            warn = " ⚠" if not e.pth else ""
            item = QListWidgetItem(mark + e.label + warn)
            item.setData(Qt.ItemDataRole.UserRole, e.name)
            self.model_list.addItem(item)
            if e.name == current:
                self.model_list.setCurrentItem(item)
        self.model_list.blockSignals(False)
        if self.model_list.currentItem() is None and self.model_list.count():
            self.model_list.setCurrentRow(0)
        self._show_selected_model()
        self._update_active_labels()

    def _selected_model(self):
        if not hasattr(self, "model_list"):
            return None
        item = self.model_list.currentItem()
        if item is None:
            return None
        name = item.data(Qt.ItemDataRole.UserRole)
        return next((e for e in getattr(self, "models", []) if e.name == name), None)

    def _active_model(self):
        name = self.settings.get("active_model")
        return next((e for e in getattr(self, "models", []) if e.name == name), None)

    def _show_selected_model(self):
        e = self._selected_model()
        if e is None:
            self.model_info.setText(f"モデルがありません。「＋ 新しいモデルを追加」から .pth を追加してください。\n配置先: {MODELS_ROOT}")
            self.model_image.setPixmap(QPixmap())
            self.model_image.setText("画像なし")
            return
        lines = [f"<b>{e.label}</b>" + ("　<span style='color:#7fd1ff'>★ 使用中</span>"
                                         if e.name == self.settings.get("active_model") else ""),
                 f"フォルダ: {e.path}"]
        for p in e.pth_files + e.index_files:
            lines.append(f"{p.name} — {model_lib.human_size(p.stat().st_size)}")
        for problem in e.problems():
            lines.append(f"<span style='color:#ffb86b'>⚠ {problem}</span>")
        self.model_info.setText("<br>".join(lines))
        pixmap = QPixmap(str(e.image)) if e.image else QPixmap()
        if pixmap.isNull():
            self.model_image.setPixmap(QPixmap())
            self.model_image.setText("画像なし")
        else:
            self.model_image.setPixmap(pixmap.scaled(160, 160, Qt.AspectRatioMode.KeepAspectRatio,
                                                     Qt.TransformationMode.SmoothTransformation))
        prof = e.profile
        self.model_display_name.setText(prof.get("display_name") or e.name)
        self.model_voice_type.setCurrentText(prof.get("voice_type", ""))
        for key, control in self.model_profile_controls.items():
            control.setValue(float(prof.get(key, model_lib.PROFILE_DEFAULTS[key])))
        self.model_notes.setPlainText(prof.get("notes", ""))
        self.model_f0_detector.setCurrentText(prof.get("f0_detector", "rmvpe"))

    def _form_profile(self) -> dict:
        profile = {key: c.value() for key, c in self.model_profile_controls.items()}
        profile.update(display_name=self.model_display_name.text().strip(),
                       voice_type=self.model_voice_type.currentText().strip(),
                       notes=self.model_notes.toPlainText(),
                       f0_detector=self.model_f0_detector.currentText())
        return profile

    def _save_model_profile(self, quiet: bool = False):
        e = self._selected_model()
        if e is None:
            return
        model_lib.save_profile(e.path, self._form_profile())
        if e.name == self.settings.get("active_model"):
            self._load_profile_into_tuning(model_lib.load_profile(e.path))
        self._refresh_models(select=e.name)
        if not quiet:
            self.statusBar().showMessage(f"モデル「{e.name}」の設定を保存しました")

    def _activate_model(self):
        e = self._selected_model()
        if e is None:
            return
        if e.pth is None:
            QMessageBox.warning(self, "使用できません", ".pth ファイルがないモデルは使用できません。")
            return
        model_lib.save_profile(e.path, self._form_profile())
        self.settings["active_model"] = e.name
        self._save_settings()
        self._load_profile_into_tuning(model_lib.load_profile(e.path))
        self._refresh_models(select=e.name)
        self.statusBar().showMessage(f"「{e.name}」を使用中にしました • Voice Tuning にこのモデルの設定を読み込みました")

    def _load_profile_into_tuning(self, profile: dict):
        for key in ("pitch", "index_rate", "protect", "rms_mix"):
            self.tuning_controls[key].setValue(float(profile[key]))
            self.settings[key] = float(profile[key])
        self.model_f0_control.setValue(float(profile["voice_f0_hz"]))
        self.settings["model_f0_hz"] = float(profile["voice_f0_hz"])
        self.f0_detector_combo.setCurrentText(str(profile.get("f0_detector", "rmvpe")))
        self.settings["f0_detector"] = str(profile.get("f0_detector", "rmvpe"))
        self.silent_control.setValue(float(profile.get("silent_threshold_db", -60.0)))
        self.settings["silent_threshold_db"] = float(profile.get("silent_threshold_db", -60.0))
        self._save_settings()
        self._update_active_labels()

    def _pull_tuning_into_model(self):
        for key in ("pitch", "index_rate", "protect", "rms_mix"):
            self.model_profile_controls[key].setValue(self.tuning_controls[key].value())
        self.model_profile_controls["voice_f0_hz"].setValue(self.model_f0_control.value())
        self.model_profile_controls["silent_threshold_db"].setValue(self.silent_control.value())
        self.model_f0_detector.setCurrentText(self.f0_detector_combo.currentText())
        self.statusBar().showMessage("Voice Tuning の値を取り込みました（「設定を保存」で確定します）")

    def _persist_active_profile(self) -> str | None:
        e = self._active_model()
        if e is None:
            return None
        profile = model_lib.load_profile(e.path)
        for key in ("pitch", "index_rate", "protect", "rms_mix"):
            profile[key] = self.tuning_controls[key].value()
        profile["voice_f0_hz"] = self.model_f0_control.value()
        profile["f0_detector"] = self.f0_detector_combo.currentText()
        profile["silent_threshold_db"] = self.silent_control.value()
        e.profile = model_lib.save_profile(e.path, profile)
        if self._selected_model() is e:
            self._show_selected_model()
        return e.name

    def _update_active_labels(self):
        e = self._active_model()
        text = f"使用中のモデル: {e.label}" if e else "使用中のモデル: なし（Model Manager で選んでください）"
        if hasattr(self, "tuning_model_label"):
            self.tuning_model_label.setText(text)
        if hasattr(self, "overview_model_card"):
            self.overview_model_card.setText("RVC MODEL\n" + (e.label if e else "未選択"))
        self._update_recommend_status()

    def _import_model(self):
        pth, _ = QFileDialog.getOpenFileName(self, "モデル（.pth）を選択", "", "RVC model (*.pth)")
        if not pth:
            return
        index, _ = QFileDialog.getOpenFileName(self, ".index を選択（なければキャンセル）",
                                               str(Path(pth).parent), "Index (*.index)")
        image, _ = QFileDialog.getOpenFileName(self, "画像を選択（なければキャンセル）",
                                               str(Path(pth).parent), "Image (*.jpg *.jpeg *.png *.webp)")
        name, ok = QInputDialog.getText(self, "モデル名", "モデル名（半角英数字）:", text=Path(pth).stem)
        if not ok:
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            self.statusBar().showMessage("モデルをコピー中…（.index が大きいと時間がかかります）")
            QApplication.processEvents()
            entry = model_lib.import_model(MODELS_ROOT, name, Path(pth), Path(index) if index else None,
                                           Path(image) if image else None)
        except (model_lib.ModelError, OSError) as exc:
            QApplication.restoreOverrideCursor()
            QMessageBox.warning(self, "追加できません", str(exc))
            return
        QApplication.restoreOverrideCursor()
        self._refresh_models(select=entry.name)
        self.statusBar().showMessage(f"モデル「{entry.name}」を追加しました。声の高さなどを設定して「設定を保存」してください")

    def _replace_model_file(self):
        e = self._selected_model()
        if e is None:
            return
        path, _ = QFileDialog.getOpenFileName(self, "差し替えるファイルを選択", "",
                                              "Index / Image (*.index *.jpg *.jpeg *.png *.webp)")
        if not path:
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            model_lib.add_file(e, Path(path))
        except (model_lib.ModelError, OSError) as exc:
            QApplication.restoreOverrideCursor()
            QMessageBox.warning(self, "差し替えできません", str(exc))
            return
        QApplication.restoreOverrideCursor()
        self._refresh_models(select=e.name)
        self.statusBar().showMessage("差し替えました（古いファイルは models/_trash に移動しました）")

    def _rename_model(self):
        e = self._selected_model()
        if e is None:
            return
        new, ok = QInputDialog.getText(self, "名前を変更", "新しいモデル名（半角英数字）:", text=e.name)
        if not ok or new.strip() == e.name:
            return
        try:
            renamed = model_lib.rename_model(MODELS_ROOT, e.name, new)
        except (model_lib.ModelError, OSError) as exc:
            QMessageBox.warning(self, "名前を変更できません", str(exc))
            return
        if self.settings.get("active_model") == e.name:
            self.settings["active_model"] = renamed.name
            self._save_settings()
        self._refresh_models(select=renamed.name)

    def _archive_model(self):
        e = self._selected_model()
        if e is None:
            return
        answer = QMessageBox.question(self, "ゴミ箱へ移動",
                                      f"「{e.label}」を assets/models/_trash に移動します。\n"
                                      "完全には削除しないので、あとで戻せます。よろしいですか？")
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            dest = model_lib.archive_model(MODELS_ROOT, e.name)
        except (model_lib.ModelError, OSError) as exc:
            QMessageBox.warning(self, "移動できません", str(exc))
            return
        self._refresh_models()
        self.statusBar().showMessage(f"移動しました: {dest}")

    def _show_model_hashes(self):
        e = self._selected_model()
        if e is None:
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            details = [model_lib.file_details(p, with_hash=True) for p in e.pth_files + e.index_files]
        finally:
            QApplication.restoreOverrideCursor()
        text = "\n\n".join(
            f"{d['name']}\nサイズ: {model_lib.human_size(d['bytes'])}\nSHA-256: {d['sha256']}"
            + (f"\n形式: {d['format']}" if "format" in d else "") for d in details) or "ファイルがありません"
        QMessageBox.information(self, "ファイルの詳細", text)

    def _open_folder(self, path: Path):
        Path(path).mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    # ------------------------------------------------------------------ advanced model tools

    def _update_tools_status(self):
        avail = model_tools.tools_available()
        mark = lambda ok: "✓" if ok else "✗ 未インストール"
        text = f"追加ツール: PyTorch {mark(avail['torch'])} / faiss {mark(avail['faiss'])}"
        if not all(avail.values()):
            text += "　→ setup_tools.bat を実行すると使えるようになります"
        self.tools_status.setText(text)

    def _run_tool(self, title: str, job, on_success):
        if getattr(self, "_worker", None) is not None and self._worker.isRunning():
            QMessageBox.information(self, title, "別の処理が実行中です。終わるまでお待ちください。")
            return
        for b in self.tool_buttons:
            b.setEnabled(False)
        self._tool_title, self._tool_on_success = title, on_success
        self.statusBar().showMessage(f"{title}: 開始…")
        worker = ToolWorker(job, self)
        # Bound methods of this window => Qt delivers them on the UI thread (queued).
        worker.progress.connect(self._on_tool_progress)
        worker.succeeded.connect(self._on_tool_succeeded)
        worker.failed.connect(self._on_tool_failed)
        self._worker = worker
        worker.start()

    def _on_tool_progress(self, text: str):
        self.statusBar().showMessage(f"{self._tool_title}: {text}")

    def _on_tool_succeeded(self, result):
        for b in self.tool_buttons:
            b.setEnabled(True)
        self._tool_on_success(result)

    def _on_tool_failed(self, message: str):
        for b in self.tool_buttons:
            b.setEnabled(True)
        self.statusBar().showMessage(f"{self._tool_title}: 失敗しました")
        QMessageBox.warning(self, self._tool_title, message)

    def _show_model_internals(self):
        e = self._selected_model()
        if e is None or e.pth is None:
            QMessageBox.information(self, "中身の情報", ".pth のあるモデルを選んでください。")
            return

        def job(progress):
            progress(".pth を読み込み中…")
            parts = [f"■ {e.pth.name}", model_tools.format_metadata(model_tools.read_metadata(e.pth))]
            if e.index is not None:
                progress(".index を読み込み中…")
                try:
                    info = model_tools.read_index_info(e.index)
                    parts += ["", f"■ {e.index.name}",
                              f"特徴ベクトル数: {info['vectors']:,}",
                              f"次元: {info['dimension']}（v1 は 256、v2 は 768 が普通です）",
                              f"形式: {info['type']}" + (f"（IVF {info['ivf_lists']} 分割）" if "ivf_lists" in info else ""),
                              f"サイズ: {model_lib.human_size(e.index.stat().st_size)}"]
                except model_tools.ModelToolError as exc:
                    parts += ["", f"■ {e.index.name}", str(exc)]
            return "\n".join(parts)

        self._run_tool("中身の情報", job, lambda text: (
            self.statusBar().showMessage("中身の情報を読み込みました"),
            QMessageBox.information(self, f"中身の情報 — {e.label}", text)))

    def _blend_models(self):
        candidates = [m for m in self.models if m.pth is not None]
        if len(candidates) < 2:
            QMessageBox.information(self, "モデルをブレンド", "ブレンドには .pth のあるモデルが2つ以上必要です。\n先に「＋ 新しいモデルを追加」でモデルを追加してください。")
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("モデルをブレンド")
        form = QFormLayout(dialog)
        combo_a, combo_b = QComboBox(), QComboBox()
        for m in candidates:
            combo_a.addItem(m.label, m.name)
            combo_b.addItem(m.label, m.name)
        sel = self._selected_model()
        if sel is not None and combo_a.findData(sel.name) >= 0:
            combo_a.setCurrentIndex(combo_a.findData(sel.name))
        combo_b.setCurrentIndex(1 if combo_a.currentIndex() == 0 else 0)
        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setRange(0, 100)
        slider.setValue(70)
        ratio_label = QLabel()
        name_edit = QLineEdit()
        index_combo = QComboBox()
        index_combo.addItems(["A の .index を使う", "B の .index を使う", ".index なし"])

        def refresh_labels():
            pct = int(slider.value())
            ratio_label.setText(f"A {pct}%  /  B {100 - pct}%")
            name_edit.setText(f"{combo_a.currentData()}-{combo_b.currentData()}-{pct}")
            index_combo.setCurrentIndex(0 if pct >= 50 else 1)

        slider.valueChanged.connect(lambda *_: refresh_labels())
        combo_a.currentIndexChanged.connect(lambda *_: refresh_labels())
        combo_b.currentIndexChanged.connect(lambda *_: refresh_labels())
        refresh_labels()
        form.addRow("モデル A", combo_a)
        form.addRow("モデル B", combo_b)
        form.addRow("混ぜる割合", slider)
        form.addRow("", ratio_label)
        form.addRow("新しいモデル名", name_edit)
        form.addRow(".index", index_combo)
        hint = QLabel("同じ RVC バージョン・サンプルレート・ピッチ対応のモデル同士だけブレンドできます。元のモデルは変更しません。")
        hint.setWordWrap(True)
        form.addRow(hint)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        a = next(m for m in candidates if m.name == combo_a.currentData())
        b = next(m for m in candidates if m.name == combo_b.currentData())
        if a.name == b.name:
            QMessageBox.warning(self, "モデルをブレンド", "A と B には別のモデルを選んでください。")
            return
        ratio = int(slider.value()) / 100.0
        try:
            name = model_lib.validate_name(name_edit.text())
        except model_lib.ModelError as exc:
            QMessageBox.warning(self, "モデルをブレンド", str(exc))
            return
        if (MODELS_ROOT / name).exists():
            QMessageBox.warning(self, "モデルをブレンド", f"「{name}」は既にあります。別の名前にしてください。")
            return
        index_src = [a.index, b.index, None][index_combo.currentIndex()]
        profile = self._blended_profile(a, b, ratio)

        def job(progress):
            tmp = MODELS_ROOT / f".blend-{name}.pth"
            tmp.unlink(missing_ok=True)
            try:
                model_tools.blend_model_files(a.pth, b.pth, ratio, tmp, progress, a.name, b.name)
                progress("モデルフォルダを作成中…")
                return model_lib.import_model(MODELS_ROOT, name, tmp, index_src, a.image, profile)
            finally:
                tmp.unlink(missing_ok=True)

        def done(entry):
            self._refresh_models(select=entry.name)
            self.statusBar().showMessage(f"ブレンドしたモデル「{entry.name}」を作りました")
            QMessageBox.information(self, "モデルをブレンド",
                                    f"「{entry.name}」を作りました（{a.name} {round(ratio * 100)}% + {b.name} {100 - round(ratio * 100)}%）。\n"
                                    "「このモデルを使う」で選び、VCClient 側でもこのモデルを読み込んで試してください。")

        self._run_tool("モデルをブレンド", job, done)

    @staticmethod
    def _blended_profile(a, b, ratio: float) -> dict:
        pa, pb = a.profile, b.profile
        profile = dict(pa)
        fa, fb = pa.get("voice_f0_hz") or 0, pb.get("voice_f0_hz") or 0
        if fa and fb:
            profile["voice_f0_hz"] = round(fa ** ratio * fb ** (1 - ratio), 1)  # geometric mean = midpoint in semitones
        else:
            profile["voice_f0_hz"] = fa or fb
        profile["display_name"] = ""
        profile["voice_type"] = pa.get("voice_type") if ratio >= 0.5 else pb.get("voice_type")
        profile["notes"] = f"ブレンド: {a.name} {round(ratio * 100)}% + {b.name} {100 - round(ratio * 100)}%"
        return profile

    def _shrink_selected_index(self):
        e = self._selected_model()
        if e is None or e.index is None:
            QMessageBox.information(self, ".index を軽量化", ".index のあるモデルを選んでください。")
            return
        target, ok = QInputDialog.getInt(
            self, ".index を軽量化",
            f"{e.index.name}（{model_lib.human_size(e.index.stat().st_size)}）を軽くします。\n"
            "残す特徴ベクトルの数（RVC の標準は 10000）:", 10000, 1000, 1_000_000, 1000)
        if not ok:
            return
        generated = e.path / f".{e.name}.shrunk.index"

        def job(progress):
            generated.unlink(missing_ok=True)
            try:
                result = model_tools.shrink_index(e.index, generated, target, progress)
                progress("古い .index を _trash に移動中…")
                model_lib.install_generated_index(e, generated)
                return result
            finally:
                generated.unlink(missing_ok=True)

        def done(r):
            self._refresh_models(select=e.name)
            self.statusBar().showMessage(".index を軽量化しました")
            QMessageBox.information(self, ".index を軽量化",
                                    f"特徴ベクトル: {r['before_vectors']:,} → {r['after_vectors']:,}\n"
                                    f"サイズ: {model_lib.human_size(r['before_bytes'])} → {model_lib.human_size(r['after_bytes'])}\n\n"
                                    "元の .index は assets/models/_trash に残しています。声の違いを聞き比べて、"
                                    "元に戻したい場合は _trash からファイルを戻してください。")

        self._run_tool(".index を軽量化", job, done)

    def _settings_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        form = QFormLayout()
        self.api_url = QLineEdit(str(self.settings["vcclient_url"]))
        self.api_path = QLineEdit(str(self.settings["vcclient_probe_path"]))
        form.addRow("VCClient API URL", self.api_url)
        form.addRow("接続確認パス (GET)", self.api_path)
        layout.addLayout(form)
        probe = QPushButton("接続テスト")
        probe.clicked.connect(self._test_connection)
        layout.addWidget(probe)
        layout.addWidget(QLabel("GETによる疎通確認のみです。API仕様未確認の状態で設定変更リクエストは送りません。"))
        layout.addStretch()
        return page

    def _test_connection(self):
        url = self.api_url.text().strip()
        if not url.startswith(("http://", "https://")):
            QMessageBox.warning(self, "URL", "http:// または https:// で始まるURLを指定してください。")
            return
        self.settings["vcclient_url"] = url
        self.settings["vcclient_probe_path"] = self.api_path.text().strip()
        self._save_settings()
        status, body = VCClientConnector(url).probe(self.api_path.text().strip())
        level, title, message = describe_probe(status, body)
        if level == "ok":
            QMessageBox.information(self, title, message)
        else:
            QMessageBox.warning(self, title, message)


def main() -> int:
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setStyleSheet("""
        QWidget { background:#111a26; color:#e8eef6; font-size:13px; }
        QLineEdit,QComboBox,QTextEdit,QDoubleSpinBox {
            background:#1d2938; border:1px solid #34465c; border-radius:6px; padding:7px;
        }
        QPushButton { background:#29435e; border:1px solid #46627f; border-radius:8px; padding:10px 14px; }
        QPushButton:hover { background:#365b7d; }
        QTabBar::tab { background:#1b2735; padding:12px 18px; margin:2px; border-radius:6px; }
        QTabBar::tab:selected { background:#315778; }
    """)
    window = MainWindow()
    window.show()
    return app.exec()
