from __future__ import annotations

import queue
import numpy as np
import sounddevice as sd


class AudioRecorder:
    """Collect mono float32 microphone samples without blocking the audio callback."""

    def __init__(self, sample_rate: int = 48_000):
        self.sample_rate = sample_rate
        self._chunks: queue.Queue[np.ndarray] = queue.Queue()
        self._stream = None

    @property
    def recording(self) -> bool:
        return self._stream is not None

    def start(self, device: int | None = None) -> None:
        if self.recording:
            raise RuntimeError("Already recording")
        self._chunks = queue.Queue()

        def callback(indata, frames, time_info, status):
            # Copy because PortAudio reuses the callback buffer.
            self._chunks.put(indata[:, 0].copy())

        self._stream = sd.InputStream(
            device=device,
            samplerate=self.sample_rate,
            channels=1,
            dtype="float32",
            callback=callback,
            blocksize=0,
        )
        self._stream.start()

    def stop(self) -> np.ndarray:
        if self._stream is None:
            return np.zeros(0, dtype=np.float32)
        stream, self._stream = self._stream, None
        stream.stop()
        stream.close()
        chunks = []
        while not self._chunks.empty():
            chunks.append(self._chunks.get_nowait())
        return np.concatenate(chunks).astype(np.float32, copy=False) if chunks else np.zeros(0, dtype=np.float32)
