# VoiceCraft Studio

RVC voice analysis and tuning companion for **VCClient 2.x CUDA** on Windows, targeting an NVIDIA RTX 5060.

## Current implementation
- PySide6 desktop GUI (dark interface)
- Microphone enumeration and recording
- Acoustic analysis: RMS/peak dBFS, clipping ratio, spectral centroid, zero-crossing rate
- Human-readable input-quality suggestions
- Local tuning profiles (Pitch, Index Rate, Protect, RMS mix)
- Model Manager: add / choose / rename / archive RVC models with per-model settings
- Configurable VCClient HTTP connectivity probe

## Setup
1. Install **64-bit Python 3.11**.
2. Clone this repository.
3. Put your licensed model files here:
   - `assets/models/007/007.pth`
   - `assets/models/007/007.index`
4. Run `setup.bat`, then `start.bat`.

## CUDA / RTX 5060
The GUI and acoustic analyzer do not require CUDA. VCClient remains responsible for RVC inference on the RTX 5060. Install the CUDA-enabled VCClient build separately and start it before connecting.

## VCClient integration status
The first version deliberately does not send guessed write requests. VCClient 2.x API routes and payload fields must be verified against the exact installed build before applying settings. The current connector only performs a configurable GET probe. Once the API schema is confirmed, the next milestone is read-current-state → user-confirmed apply → read-back verification.

## Important
- The acoustic indicators are measurements, not an objective "human-likeness score".
- Use A/B listening with matched loudness to judge converted speech.
- Model files are not committed to Git. Keep private/licensed weights out of the repository.

## Detailed voice diagnostics (v0.2 development update)
The analyzer now reports:
- Overall and speech-only RMS / peak, speech activity and silence ratios
- Speech-frame level percentiles and dynamic range
- Noise-floor and SNR **proxies** (only when non-speech frames exist)
- F0 median/range/variation and periodicity confidence
- Spectral centroid, rolloff, bandwidth, flatness and broad band-energy ratios
- JSON, CSV and TXT report export, plus WAV export

The F0 and SNR values are lightweight estimates for troubleshooting, not calibrated studio measurements. A room with no true silent interval can make the noise estimate unreliable.

## Model Manager
Models live in `assets/models/<name>/` (one `.pth`, optional `.index` and image). From the **Model Manager** tab you can:
- add a model (`.pth` + optional `.index` / image are copied in; existing models are never overwritten)
- choose the model in use (★); its saved settings are loaded into **Voice Tuning**
- edit per-model settings: display name, voice type, the model's voice pitch (Hz), Pitch / Index Rate / Protect / RMS Mix, notes — saved to `model.json` in the model folder
- replace the `.index` or image, rename, show file sizes and SHA-256, open the folder
- move a model to `assets/models/_trash` (never deleted outright)

### Model tools (optional: run `setup_tools.bat` once)
`setup_tools.bat` installs CPU builds of PyTorch and faiss into `.venv` (`requirements-tools.txt`). Then the Model Manager offers:
- **中身の情報** — reads the `.pth` header (RVC version, sample rate, pitch support, parameter count, info text) and the `.index` (vector count, dimension). `.pth` files are loaded with `torch.load(weights_only=True)` only; files that need a full unpickle are refused.
- **モデルをブレンド** — weighted average of two compatible models (same RVC version, sample rate and pitch support) saved as a new model; choose which `.index` to use. Sources are not modified.
- **.index を軽量化** — reduces the `.index` to N k-means representatives (RVC's standard is 10,000) and rebuilds it the way RVC does; the original is moved to `assets/models/_trash`.

Saving in **Voice Tuning** (or auto-tuning after analysis) also updates the active model's settings. `.pth` weights are never modified or unpickled. Loading a model into VCClient is not automated yet (its API is still unverified).

## Automatic tuning from the voice report
After each recording is analysed, VoiceCraft updates the **Voice Tuning** values automatically (can be turned off with the checkbox) and adds section 07 to the report with the reason for each value:
- **Pitch**: `12 × log2(model F0 ÷ your F0 median)`, rounded. Enter the model's voice pitch in **モデルの声の高さ (Hz)**; while it is unset, Pitch is left unchanged.
- **Protect**: raised from 0.33 when pitch tracking is unstable (low periodicity confidence or large F0 spread).
- **Index Rate**: lowered from 0.65 when the SNR proxy indicates a noisy room.
- **RMS Mix**: adjusted from 0.25 when the speech dynamic range is very large or very small.
Recording advice (gain, muffled mic placement) is shown alongside but never changes values. Suggestions are starting points for A/B listening.

Run the analyzer unit tests with:
`python -m unittest discover -s tests`

## Research tools (separate)
`research/` contains the independent KANON KAS research package (KAS-3.68 identifier reconciliation). It does not affect VoiceCraft Studio. See `research/README.md`.
