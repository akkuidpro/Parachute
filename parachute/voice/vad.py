"""Cut the microphone stream into utterances with voice activity detection.

Audio: 16 kHz, mono, 16-bit, 30 ms frames (480 samples = 960 bytes).
Everything stays in memory; finished utterances are handed on and dropped.
"""

from __future__ import annotations

from collections import deque
from typing import Callable

SAMPLE_RATE = 16000
FRAME_MS = 30
FRAME_SAMPLES = SAMPLE_RATE * FRAME_MS // 1000
FRAME_BYTES = FRAME_SAMPLES * 2


def webrtc_detector(aggressiveness: int) -> Callable[[bytes], bool]:
    import webrtcvad

    vad = webrtcvad.Vad(aggressiveness)
    return lambda frame: vad.is_speech(frame, SAMPLE_RATE)


class Segmenter:
    """Feed 30 ms frames; get back a complete utterance (bytes) when one ends."""

    def __init__(
        self,
        is_speech: Callable[[bytes], bool],
        *,
        start_frames: int = 8,  # look at the last 240 ms ...
        start_ratio: float = 0.75,  # ... and start when 75% of it is speech
        end_silence_ms: int = 800,
        max_ms: int = 15000,
        min_ms: int = 300,
        pre_roll_ms: int = 300,
    ):
        self.is_speech = is_speech
        self.ring: deque[tuple[bytes, bool]] = deque(maxlen=start_frames)
        # A little audio from before speech was detected, so the first sound of a word is not cut.
        self.pre: deque[bytes] = deque(maxlen=start_frames + pre_roll_ms // FRAME_MS)
        self.start_ratio = start_ratio
        self.end_frames = end_silence_ms // FRAME_MS
        self.max_frames = max_ms // FRAME_MS
        self.min_frames = min_ms // FRAME_MS
        self.reset()

    def reset(self) -> None:
        self.ring.clear()
        self.pre.clear()
        self.active = False
        self.frames: list[bytes] = []
        self.silence = 0
        self.voiced = 0

    def push(self, frame: bytes) -> bytes | None:
        if len(frame) != FRAME_BYTES:
            return None
        speech = self.is_speech(frame)
        if not self.active:
            self.ring.append((frame, speech))
            self.pre.append(frame)
            if len(self.ring) == self.ring.maxlen and sum(s for _, s in self.ring) >= self.start_ratio * len(self.ring):
                self.active = True
                self.frames = list(self.pre)  # keep the start of the first word (and a bit before)
                self.voiced = sum(s for _, s in self.ring)
                self.ring.clear()
                self.silence = 0
            return None
        self.frames.append(frame)
        if speech:
            self.voiced += 1
            self.silence = 0
        else:
            self.silence += 1
        if self.silence >= self.end_frames or len(self.frames) >= self.max_frames:
            audio = b"".join(self.frames)
            enough = self.voiced >= self.min_frames
            self.reset()
            return audio if enough else None
        return None
