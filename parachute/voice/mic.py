"""The microphone. open() starts the stream, close() fully closes it (Windows'
microphone-in-use indicator goes off). Frames live in a small in-memory queue."""

from __future__ import annotations

import logging
import queue

from parachute.voice.vad import FRAME_SAMPLES, SAMPLE_RATE

log = logging.getLogger("parachute.voice")


class Microphone:
    def __init__(self, device: int | str | None = None, max_queue: int = 1000):
        self.device = device
        self.frames: queue.Queue[bytes] = queue.Queue(maxsize=max_queue)  # ~30 s
        self._stream = None

    @property
    def is_open(self) -> bool:
        return self._stream is not None

    def _callback(self, indata, frames, time_info, status) -> None:
        try:
            self.frames.put_nowait(bytes(indata))
        except queue.Full:
            pass  # drop audio rather than grow memory

    def open(self) -> None:
        if self._stream:
            return
        import sounddevice as sd

        self._stream = sd.RawInputStream(
            samplerate=SAMPLE_RATE, channels=1, dtype="int16", blocksize=FRAME_SAMPLES,
            device=self.device, callback=self._callback,
        )
        self._stream.start()
        log.info("Microphone opened")

    def close(self) -> None:
        if not self._stream:
            return
        try:
            self._stream.stop()
            self._stream.close()
        finally:
            self._stream = None
            while not self.frames.empty():  # forget buffered audio
                try:
                    self.frames.get_nowait()
                except queue.Empty:
                    break
            log.info("Microphone closed")

    def backlog(self) -> int:
        """Frames recorded but not read yet (each 30 ms)."""
        return self.frames.qsize()

    def read(self, timeout: float = 0.2) -> bytes | None:
        try:
            return self.frames.get(timeout=timeout)
        except queue.Empty:
            return None
