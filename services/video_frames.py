"""What a video recording shows: the pictures worth reading.

Clio transcribes the speech in a recording (services/audio_transcriber.py).
This module finds what was on screen while it was said: a slide, a shared
window, anything that stayed put long enough to read. It does not read the
text itself; it writes one image per picture for the OCR engine or the vision
model (services/document_extractor.py, ``_screen_text``).

A recording is decoded with PyAV, which the audio extras already install and
which bundles the FFmpeg libraries, so no ffmpeg binary is needed. Reading
every frame of an hour of video would take longer than transcribing it, so:

* the picture is looked at about once a second, and where the file has
  keyframes often enough only those are decoded: about 25 seconds for an hour
  of 1080p on four cores, against one to three minutes for every frame, which
  is what a file with keyframes far apart gets;
* a look that shows the same picture as the one before belongs to the same
  *shot*, and each shot is read once, from its last look, so words added to a
  slide while it is up are read with it;
* a shot too short to read (a fade, a window dragged across) is dropped, and a
  recording with more shots than ``max_shots`` keeps the ones shown longest.

With keyframes only, a new picture is noticed at the first keyframe that
shows it. Most encoders put one where the picture changes; with those that do
not, the time given for a slide can be late by the distance between keyframes.

"The same picture" allows for what moves on a screen without changing what it
says. A pointer, a clock or a word being typed changes too little to count. A
speaker's camera, or a video playing in a slide, changes all the time, and a
part of the picture that changes at every look is left out of the comparison
until it has been still for a while.
"""

from __future__ import annotations

import heapq
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Tuple

logger = logging.getLogger(__name__)

# The recordings that have a picture. The rest of AUDIO_EXTENSIONS is sound only.
VIDEO_EXTENSIONS = {".mp4", ".m4v", ".mov", ".mkv", ".webm", ".avi", ".wmv", ".mpeg"}

# How often the picture is looked at, and the most pictures read from one
# recording. Each one read is an OCR run of about a second or a call to the
# vision model, so the second number is what bounds the cost of a recording.
SAMPLE_SECONDS = 1.0
MAX_SHOTS = 120

# A frame is compared as a small grey grid: 160 x 90 cells, each about the
# size of a letter on a slide, so different words in the same place differ.
GRID = (160, 90)
# Out of 255. Compression moves a cell a level or two; ink moves it far more.
CELL_CHANGE = 12
# This share of the cells must change for the picture to be a new one: about
# one line of a slide. Less is a pointer, a clock, a word typed.
MIN_CHANGED = 0.01
# How a part of the picture comes to be ignored as moving. Each cell keeps a
# count of its recent changes that fades by FADE at every look; a cell that
# changed at three looks in a row passes LIVE and is ignored until it has been
# still for QUIET_SECONDS and at least QUIET_LOOKS looks. One change, as when
# a slide is replaced, never reaches LIVE. When CAME_TO_REST of the picture
# comes to rest at once (the speaker's camera gives way to slides, a video
# ends), that is a new picture.
FADE = 0.7
LIVE = 2.0
QUIET_SECONDS = 5.0
QUIET_LOOKS = 2
CAME_TO_REST = 0.2
# A picture shown for less than this is a transition, not something to read.
MIN_SHOT_SECONDS = 3.0
# Keyframes further apart than this are too few to sample from.
SPARSE_KEYFRAME_SECONDS = 12.0
# The tallest image handed to OCR. A 4K screen is scaled down to this; text
# that was readable on it still is, and Tesseract takes a quarter of the time.
MAX_FRAME_HEIGHT = 1440


@dataclass
class Shot:
    """One picture: when it came on screen, when it left, and the frame kept from it."""

    start: float
    end: float
    frame: Any

    @property
    def seconds(self) -> float:
        return self.end - self.start


class Watcher:
    """Looks at one grid after another and says when the picture is a new one."""

    def __init__(self):
        self._reference = None  # the picture the current shot began with
        self._previous = None
        self._activity = None
        self._last_change = None
        self._quiet_looks = None
        self._moving = None

    def look(self, cells, seconds: float) -> Optional[Tuple[float, bool]]:
        """None while this grid (from :func:`grid`) shows the current shot's picture.

        For a new picture, when it began and whether the shot before it was
        only motion: a camera or a video that has now stopped, with nothing in
        it that stayed put to be read.
        """
        import numpy as np

        cells = cells.astype(np.int16)
        if self._reference is None:
            self._reference = self._previous = cells
            self._activity = np.zeros(cells.shape, dtype=np.float32)
            self._last_change = np.full(cells.shape, -np.inf)
            self._quiet_looks = np.zeros(cells.shape, dtype=np.int32)
            self._moving = np.zeros(cells.shape, dtype=bool)
            return seconds, False
        changed_now = np.abs(cells - self._previous) > CELL_CHANGE
        self._activity = self._activity * FADE + changed_now
        self._last_change = np.where(changed_now, seconds, self._last_change)
        self._quiet_looks = np.where(changed_now, 0, self._quiet_looks + 1)
        was_moving = self._moving
        still = (seconds - self._last_change >= QUIET_SECONDS) & (self._quiet_looks >= QUIET_LOOKS)
        self._moving = (self._activity >= LIVE) | (was_moving & ~still)
        self._previous = cells
        # A moving part follows the picture, so a camera tile whose speaker
        # sits still for a moment is not a change when it stops.
        self._reference = np.where(was_moving | self._moving, cells, self._reference)
        at_rest = was_moving & ~self._moving
        if int(at_rest.sum()) >= CAME_TO_REST * cells.size:
            self._reference = cells
            return float(np.median(self._last_change[at_rest])), True
        if int((np.abs(cells - self._reference) > CELL_CHANGE).sum()) < MIN_CHANGED * cells.size:
            return None
        self._reference = cells
        return seconds, False


def pick_shots(
    samples: Iterable[Tuple[float, Any, Any]],
    *,
    max_shots: int = 0,
    end: Optional[float] = None,
    min_seconds: float = MIN_SHOT_SECONDS,
    keep: Callable[[Any], Any] = lambda frame: frame,
    drop: Callable[[Any], None] = lambda kept: None,
) -> List[Shot]:
    """The shots in a run of samples, in order.

    ``samples`` yields ``(seconds, grid, frame)`` in time order. Each shot
    carries ``keep(frame)`` for its last sample; ``drop`` is called with that
    value for a shot that loses its place to a longer one, so a caller that
    writes frames to disk holds at most ``max_shots`` of them (0 = no limit).
    ``end`` is where the recording stops, for the last shot's length.
    """
    longest: List[Tuple[float, float, Shot]] = []  # a heap: the shortest kept shot first
    watcher = Watcher()
    seen = False
    start = last = 0.0
    held = None

    def close(until: float) -> None:
        if not seen or until - start < min_seconds:
            return
        if max_shots and len(longest) >= max_shots and until - start <= longest[0][0]:
            return
        shot = Shot(start=start, end=until, frame=keep(held))
        heapq.heappush(longest, (shot.seconds, -shot.start, shot))  # of two as long, the earlier stays
        if max_shots and len(longest) > max_shots:
            drop(heapq.heappop(longest)[2].frame)

    step = 0.0
    for seconds, cells, frame in samples:
        new = watcher.look(cells, seconds)
        if new is not None:
            began, only_motion = new
            if not only_motion:
                close(seconds)
            start = began
        else:
            step = max(step, seconds - last)
        seen, held, last = True, frame, seconds
    # Without the recording's length, the last picture is taken to stay for one more sample.
    close(max(end or 0.0, last + step))
    return sorted((entry[2] for entry in longest), key=lambda shot: shot.start)


def _lines(text: str) -> set:
    """The lines of a reading, as compared: letters and digits only, any case."""
    found = set()
    for line in text.splitlines():
        key = "".join(ch for ch in line.casefold() if ch.isalnum())
        if len(key) >= 3:
            found.add(key)
    return found


def _within(lines: set, other: set) -> bool:
    """Whether nearly every line of one reading is in another. OCR misreads a line now and then."""
    return bool(lines) and len(lines & other) >= 0.8 * len(lines)


def settle(readings: Iterable[Tuple[float, str]]) -> List[Tuple[float, str]]:
    """What was on screen, from the text read off each shot, with repeats folded together.

    ``readings`` is ``(seconds, text)`` in order. A reading with no words in
    it (people on camera, read by an OCR engine) is left out. One that says
    nothing the reading before did not is dropped. One that repeats the
    reading before and adds to it (a slide that builds up, a terminal that
    fills) replaces it and keeps its time, the moment the picture first showed.
    """
    import re

    settled: List[Tuple[float, str]] = []
    before: set = set()
    for seconds, text in readings:
        text = (text or "").strip()
        if len(re.findall(r"[^\W\d_]{3,}", text)) < 2:
            continue
        lines = _lines(text)
        if settled and _within(lines, before):
            continue
        if settled and _within(before, lines):
            settled[-1] = (settled[-1][0], text)
        else:
            settled.append((seconds, text))
        before = lines
    return settled


def grid(frame):
    """A video frame as the small grey grid a :class:`Watcher` compares."""
    return frame.reformat(width=GRID[0], height=GRID[1], format="gray").to_ndarray()


def _picture_stream(container):
    """The moving picture in a file, or None. Cover art in an audio file is not one."""
    try:
        from av.stream import Disposition

        cover = int(Disposition.attached_pic)
    except Exception:  # noqa: BLE001 - a PyAV that does not say; every video stream is a picture
        cover = 0
    for stream in container.streams.video:
        if not (cover and int(stream.disposition) & cover):
            return stream
    return None


def keyframes_are_sparse(path: Path, look_seconds: float = 120.0) -> bool:
    """Whether the start of a recording has too few keyframes to sample from.

    Read from the packets alone, without decoding anything.
    """
    import av

    with av.open(str(path)) as container:
        stream = _picture_stream(container)
        if stream is None:
            return False
        first = last = None
        keyframes = 0
        for packet in container.demux(stream):
            if packet.pts is None:
                continue
            seconds = float(packet.pts * stream.time_base)
            first = seconds if first is None else first
            last = seconds if last is None else max(last, seconds)
            keyframes += bool(packet.is_keyframe)
            if seconds - first > look_seconds:
                break
        return first is not None and (last - first) / max(1, keyframes) > SPARSE_KEYFRAME_SECONDS


def _duration(container, stream) -> Optional[float]:
    if stream.duration is not None and stream.time_base is not None:
        return float(stream.duration * stream.time_base)
    if container.duration is not None:
        return container.duration / 1_000_000
    return None


def sample_frames(path: Path, interval: float, keyframes_only: bool = True) -> Iterator[Tuple[float, Any]]:
    """``(seconds, frame)`` about every ``interval`` seconds of a recording's picture.

    With ``keyframes_only`` the decoder skips every frame that is not a
    keyframe, so samples fall on keyframes and may be further apart than
    ``interval``. Otherwise it skips only the frames no other frame is built
    from. Seconds count from the start of the picture. A file that stops
    decoding part way gives what came before.
    """
    import av

    with av.open(str(path)) as container:
        stream = _picture_stream(container)
        if stream is None:
            return
        stream.thread_type = "AUTO"
        stream.codec_context.skip_frame = "NONKEY" if keyframes_only else "NONREF"
        origin = None
        due = 0.0
        try:
            for frame in container.decode(stream):
                if frame.pts is None:
                    continue
                seconds = float(frame.pts * stream.time_base)
                if origin is None:
                    origin = seconds
                seconds -= origin
                if seconds + 1e-6 < due:
                    continue
                due = seconds + interval
                yield seconds, frame
        except av.error.FFmpegError as e:
            logger.warning(f"The picture in {Path(path).name} could not be decoded past {due:.0f} s: {e}")


def _save(frame, path: Path) -> None:
    """A frame as a PNG: lossless, because the next thing to see it reads small text."""
    height = min(frame.height, MAX_FRAME_HEIGHT)
    width = max(2, round(frame.width * height / frame.height))
    if height != frame.height:
        frame = frame.reformat(width=width, height=height)
    frame.to_image().save(path, format="PNG", compress_level=1)


def write_shots(path: Path, out_dir: Path, *, interval: float, max_shots: int) -> List[Dict[str, Any]]:
    """Write the frame to read for each shot of a recording into ``out_dir``.

    Returns ``[{"start": seconds, "end": seconds, "file": name}]`` in order;
    an empty list for a file with no picture.
    """
    import av

    path, out_dir = Path(path), Path(out_dir)
    with av.open(str(path)) as container:
        stream = _picture_stream(container)
        if stream is None:
            return []
        length = _duration(container, stream)
    keyframes_only = not keyframes_are_sparse(path)
    if not keyframes_only:
        logger.info(f"{path.name} has few keyframes, so every frame is decoded to find what was on screen")

    written = 0

    def keep(frame) -> str:
        nonlocal written
        written += 1
        name = f"shot{written:05d}.png"
        _save(frame, out_dir / name)
        return name

    def drop(name: str) -> None:
        (out_dir / name).unlink(missing_ok=True)

    samples = ((seconds, grid(frame), frame) for seconds, frame in sample_frames(path, interval, keyframes_only))
    shots = pick_shots(samples, max_shots=max_shots, end=length, keep=keep, drop=drop)
    return [{"start": round(shot.start, 2), "end": round(shot.end, 2), "file": shot.frame} for shot in shots]
