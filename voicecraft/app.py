from __future__ import annotations

import json
import sys
from pathlib import Path

import sounddevice as sd
import soundfile as sf
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDoubleSpinBox, QFormLayout, QHBoxLayout,
    QLabel, QLineEdit, QMainWindow, QMessageBox, QPushButton, QTabWidget,
    QTextEdit, QVBoxLayout, QWidget,
)

from .analyzer import analyze, recommendations
from .audio import AudioRecorder
from .vcclient import VCClientConnector

ROOT = Path(__file__).resolve().parents[1]
MODEL_DIR = ROOT / "assets" / "models" / "007"
RECORDINGS_DIR = ROOT / "recordings"
CONFIG_PATH = ROOT / "config" / "settings.json"


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("VoiceCraft Studio")
        self.resize(1120, 760)
        self.settings = self._load_settings()
        self.recorder: AudioRecorder | None = None

        self.tabs = QTabWidget()
        self.setCentralWidget(self.tabs)
        self.tabs.addTab(self._overview_page(), "Overview")
        self.tabs.addTab(self._analyzer_page(), "Voice Analyzer")
        self.tabs.addTab(self._tuning_page(), "Voice Tuning")
        self.tabs.addTab(self._models_page(), "Model Manager")
        self.tabs.addTab(self._settings_page(), "Settings")
        self.statusBar().showMessage("Ready • safe mode")

    def _load_settings(self) -> dict:
        defaults = {
            "sample_rate": 48000,
            "vcclient_url": "http://127.0.0.1:18888",
            "vcclient_probe_path": "/",
            "pitch": 0.0,
            "index_rate": 0.65,
            "protect": 0.33,
            "rms_mix": 0.25,
        }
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
        title.setStyleSheet("font-size: 27px; font-weight: 700; padding: 12px;")
        layout.addWidget(title)
        subtitle = QLabel("RVC Voice Analysis  /  Naturalness Tuning  /  VCClient 2.x CUDA")
        subtitle.setStyleSheet("color: #aab8c8; padding-left: 14px;")
        layout.addWidget(subtitle)

        row = QHBoxLayout()
        for text in (
            "MICROPHONE\nInput analyzer ready",
            "VCCLIENT\nAPI schema pending verification",
            "GPU TARGET\nNVIDIA RTX 5060",
        ):
            card = QLabel(text)
            card.setAlignment(Qt.AlignmentFlag.AlignCenter)
            card.setMinimumHeight(105)
            card.setStyleSheet("background:#202c3c; border-radius:12px; padding:16px; font-size:15px;")
            row.addWidget(card)
        layout.addLayout(row)

        note = QLabel(
            "初期版はマイク録音・音響分析・設定プロファイル・007モデル確認を提供します。"
            "VCClientへの設定書き込みは、実機のAPI仕様を確認してから有効化します。"
        )
        note.setWordWrap(True)
        note.setStyleSheet("padding: 14px; color: #c4ceda;")
        layout.addWidget(note)
        layout.addStretch()
        return page

    def _analyzer_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        row = QHBoxLayout()
        self.device_combo = QComboBox()
        try:
            for index, device in enumerate(sd.query_devices()):
                if device["max_input_channels"] > 0:
                    self.device_combo.addItem(f'{index}: {device["name"]}', index)
        except Exception as exc:
            self.device_combo.addItem(f"Audio device error: {exc}", None)
        row.addWidget(QLabel("Microphone"))
        row.addWidget(self.device_combo, 1)

        self.record_button = QPushButton("● Start recording")
        self.record_button.clicked.connect(self._toggle_recording)
        row.addWidget(self.record_button)
        layout.addLayout(row)

        self.analysis_output = QTextEdit()
        self.analysis_output.setReadOnly(True)
        self.analysis_output.setPlaceholderText("5〜10秒ほど、普段の会話の声で話して録音してください。")
        layout.addWidget(self.analysis_output, 1)
        return page

    def _toggle_recording(self) -> None:
        if self.recorder is None:
            try:
                self.recorder = AudioRecorder(int(self.settings["sample_rate"]))
                self.recorder.start(self.device_combo.currentData())
                self.record_button.setText("■ Stop recording")
                self.statusBar().showMessage("Recording…")
            except Exception as exc:
                self.recorder = None
                QMessageBox.critical(self, "Microphone error", str(exc))
            return

        try:
            samples = self.recorder.stop()
            self.recorder = None
            self.record_button.setText("● Start recording")
            if samples.size < 1000:
                QMessageBox.warning(self, "Recording", "録音が短すぎます。もう一度録音してください。")
                return

            metrics = analyze(samples, int(self.settings["sample_rate"]))
            sections = [
                ("録音・入力", [
                    ("録音時間", f'{metrics["duration_s"]:.1f} 秒'),
                    ("サンプルレート", f'{metrics["sample_rate_hz"]:,} Hz'),
                    ("全体 RMS", f'{metrics["overall_rms_dbfs"]:.1f} dBFS'),
                    ("全体ピーク", f'{metrics["overall_peak_dbfs"]:.1f} dBFS'),
                    ("クリッピング", f'{metrics["clipping_percent"]:.3f} %'),
                ]),
                ("発話区間の検出", [
                    ("発話率", f'{metrics["speech_activity_percent"]:.1f} %'),
                    ("無音率", f'{metrics["silence_percent"]:.1f} %'),
                    ("発話 RMS", f'{metrics["speech_rms_dbfs"]:.1f} dBFS'),
                    ("発話ピーク", f'{metrics["speech_peak_dbfs"]:.1f} dBFS'),
                    ("発話音量幅", f'{metrics["speech_dynamic_range_db"]:.1f} dB'),
                    ("発話フレーム RMS P10/P50/P90",
                     f'{metrics["speech_frame_rms_p10_dbfs"]:.1f} / {metrics["speech_frame_rms_p50_dbfs"]:.1f} / {metrics["speech_frame_rms_p90_dbfs"]:.1f} dBFS'),
                ]),
                ("声の高さ・抑揚", [
                    ("推定平均F0", f'{metrics["f0_median_hz"]:.1f} Hz' if metrics["f0_median_hz"] else "推定できず"),
                    ("F0 10〜90 percentile", f'{metrics["f0_p10_hz"]:.1f}〜{metrics["f0_p90_hz"]:.1f} Hz' if metrics["f0_median_hz"] else "—"),
                    ("F0標準偏差", f'{metrics["f0_std_hz"]:.1f} Hz' if metrics["f0_median_hz"] else "—"),
                    ("有声音フレーム率", f'{metrics["voiced_frame_percent"]:.1f} %'),
                    ("ピッチ推定信頼度", f'{metrics["pitch_confidence_mean"]:.2f}'),
                ]),
                ("声質・スペクトル", [
                    ("スペクトル重心", f'{metrics["spectral_centroid_hz"]:.1f} Hz'),
                    ("スペクトルロールオフ 85%", f'{metrics["spectral_rolloff_85_hz"]:.1f} Hz'),
                    ("スペクトル帯域幅", f'{metrics["spectral_bandwidth_hz"]:.1f} Hz'),
                    ("スペクトル平坦度", f'{metrics["spectral_flatness"]:.3f}'),
                    ("ゼロ交差率（発話）", f'{metrics["zero_crossing_rate_speech"]:.3f}'),
                ]),
            ]
            lines = ["VOICECRAFT — VOICE ANALYSIS", "=" * 54]
            for title, values in sections:
                lines.extend(["", f"[ {title} ]"])
                lines.extend(f"{name:<26} {value}" for name, value in values)
            lines.extend(["", "[ 改善アドバイス ]"])
            lines.extend(f"• {tip}" for tip in recommendations(metrics))
            lines.extend([
                "",
                "[ 測定上の注意 ]",
                "F0は自己相関による概算です。声質・性別・年齢・人間らしさを断定する指標ではありません。",
                "スペクトル重心は明るさの傾向を示す値で、良し悪しを直接表すものではありません。",
            ])
            self.analysis_output.setPlainText("\\n".join(lines))

            RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
            sf.write(RECORDINGS_DIR / "last_input.wav", samples, int(self.settings["sample_rate"]))
            self.statusBar().showMessage("Analysis complete • recordings/last_input.wav")
        except Exception as exc:
            self.recorder = None
            self.record_button.setText("● Start recording")
            QMessageBox.critical(self, "Analysis error", str(exc))

    def _tuning_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        form = QFormLayout()
        self.tuning_controls = {}
        specs = [
            ("pitch", "Pitch / semitones", -24, 24, 0.0, 1.0),
            ("index_rate", "Index Rate", 0, 1, 0.65, 0.01),
            ("protect", "Protect", 0, 0.5, 0.33, 0.01),
            ("rms_mix", "RMS Mix", 0, 1, 0.25, 0.01),
        ]
        for key, label, low, high, default, step in specs:
            control = QDoubleSpinBox()
            control.setRange(low, high)
            control.setDecimals(2)
            control.setSingleStep(step)
            control.setValue(float(self.settings.get(key, default)))
            self.tuning_controls[key] = control
            form.addRow(label, control)
        layout.addLayout(form)

        save_button = QPushButton("Save tuning profile")
        save_button.clicked.connect(self._save_tuning)
        layout.addWidget(save_button)
        explanation = QLabel(
            "ここでの値はVoiceCraftのローカルプロファイルに保存されます。"
            "VCClient側への適用は、2.x実機のAPIパラメータ名・範囲を照合した後に追加します。"
        )
        explanation.setWordWrap(True)
        layout.addWidget(explanation)
        layout.addStretch()
        return page

    def _save_tuning(self) -> None:
        for key, control in self.tuning_controls.items():
            self.settings[key] = control.value()
        self._save_settings()
        QMessageBox.information(self, "Saved", "設定プロファイルを保存しました。")

    def _models_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        self.model_status = QLabel()
        self.model_status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.model_status)
        refresh = QPushButton("Refresh model status")
        refresh.clicked.connect(self._refresh_models)
        layout.addWidget(refresh)
        self._refresh_models()
        layout.addStretch()
        return page

    def _refresh_models(self) -> None:
        pth = MODEL_DIR / "007.pth"
        index = MODEL_DIR / "007.index"
        self.model_status.setText(
            f"007.pth: {'FOUND' if pth.is_file() else 'MISSING'}\n"
            f"007.index: {'FOUND' if index.is_file() else 'MISSING'}\n\n"
            f"Expected folder:\n{MODEL_DIR}"
        )

    def _settings_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        form = QFormLayout()
        self.api_url = QLineEdit(str(self.settings["vcclient_url"]))
        self.api_path = QLineEdit(str(self.settings["vcclient_probe_path"]))
        form.addRow("VCClient API base URL", self.api_url)
        form.addRow("Probe path", self.api_path)
        layout.addLayout(form)

        probe = QPushButton("Test connection")
        probe.clicked.connect(self._test_connection)
        layout.addWidget(probe)
        layout.addWidget(QLabel(
            "安全のため接続テストはGETのみです。API仕様未確認の状態で設定変更リクエストは送りません。"
        ))
        layout.addStretch()
        return page

    def _test_connection(self) -> None:
        url = self.api_url.text().strip()
        if not url.startswith(("http://127.0.0.1", "http://localhost", "https://", "http://")):
            QMessageBox.warning(self, "Invalid URL", "接続先URLを確認してください。")
            return
        self.settings["vcclient_url"] = url
        self.settings["vcclient_probe_path"] = self.api_path.text().strip()
        self._save_settings()
        status, body = VCClientConnector(url).probe(self.api_path.text().strip())
        if status is None:
            QMessageBox.warning(self, "Connection failed", body)
        else:
            QMessageBox.information(self, "HTTP response", f"HTTP {status}\n\n{body}")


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
