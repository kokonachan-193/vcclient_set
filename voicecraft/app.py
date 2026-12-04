from __future__ import annotations

import csv
import json
import sys
from datetime import datetime
from pathlib import Path

import sounddevice as sd
import soundfile as sf
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout,
    QHBoxLayout, QLabel, QLineEdit, QMainWindow, QMessageBox, QPushButton,
    QTabWidget, QTextEdit, QVBoxLayout, QWidget,
)

from .analyzer import analyze, recommendations
from .audio import AudioRecorder
from .tuning import TuningSuggestion, suggest_tuning
from .vcclient import VCClientConnector, describe_probe

ROOT = Path(__file__).resolve().parents[1]
MODEL_DIR = ROOT / "assets" / "models" / "007"
RECORDINGS_DIR = ROOT / "recordings"
CONFIG_PATH = ROOT / "config" / "settings.json"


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
        self.tabs.addTab(self._models_page(), "Model Manager")
        self.tabs.addTab(self._settings_page(), "Settings")
        self.statusBar().showMessage("Ready • Voice diagnostics")

    def _load_settings(self) -> dict:
        defaults = {"sample_rate": 48000, "vcclient_url": "http://127.0.0.1:18888",
                    "vcclient_probe_path": "/", "pitch": 0.0, "index_rate": 0.65,
                    "protect": 0.33, "rms_mix": 0.25, "model_f0_hz": 0.0, "auto_tune": True}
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
            ("RVC MODEL", "007.pth / 007.index 検出"),
            ("VCCLIENT", "API仕様確認後に安全に連携"),
        ]:
            card = QLabel(f"{title_text}\n{detail}")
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
        self.model_f0_control = QDoubleSpinBox()
        self.model_f0_control.setRange(0, 1000)
        self.model_f0_control.setDecimals(1)
        self.model_f0_control.setSingleStep(1.0)
        self.model_f0_control.setSuffix(" Hz")
        self.model_f0_control.setSpecialValueText("未設定")
        self.model_f0_control.setValue(float(self.settings.get("model_f0_hz", 0.0)))
        form.addRow("モデルの声の高さ", self.model_f0_control)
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
        self._save_settings()
        QMessageBox.information(self, "保存", "プロファイルを保存しました。")

    def _models_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        self.model_status = QLabel()
        self.model_status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.model_status)
        refresh = QPushButton("モデル状態を更新")
        refresh.clicked.connect(self._refresh_models)
        layout.addWidget(refresh)
        self._refresh_models()
        layout.addStretch()
        return page

    def _refresh_models(self):
        pth, index = MODEL_DIR / "007.pth", MODEL_DIR / "007.index"
        self.model_status.setText(
            f"007.pth: {'検出' if pth.is_file() else '未検出'}\n"
            f"007.index: {'検出' if index.is_file() else '未検出'}\n\n配置先: {MODEL_DIR}"
        )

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
