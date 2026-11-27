"""What a video shows on screen is read once per picture, and only when it can be.

Three parts: which frames are picked (services/video_frames.py, on small grids
with no video involved), the same on real files written with PyAV, and how the
extractor puts what was read into the transcript, or leaves the transcript
alone when nothing on this server can read a picture.
"""

import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from services import audio_transcriber, document_extractor, feature_status, video_frames
from services.document_extractor import DocumentExtractor
from services.video_frames import Watcher, pick_shots, settle

ROWS, COLS = video_frames.GRID[1], video_frames.GRID[0]


def slide(seed: int) -> np.ndarray:
    """A grid like a slide: a pale page with five lines of 'text' on it."""
    rng = np.random.default_rng(seed)
    cells = np.full((ROWS, COLS), 245, dtype=np.uint8)
    for row in (10, 25, 38, 51, 64):
        width = int(rng.integers(70, 130))
        cells[row:row + 3, 12:12 + width] = rng.integers(40, 200, size=(3, width))
    return cells


def with_camera(cells: np.ndarray, seed: int) -> np.ndarray:
    """The same picture with a speaker's camera tile moving in the corner."""
    out = cells.copy()
    out[70:88, 130:158] = np.random.default_rng(seed).integers(0, 255, size=(18, 28))
    return out


def shots_of(pictures, **options):
    """pick_shots over (seconds, grid) pairs, each frame labelled by its time."""
    return pick_shots(((seconds, cells, seconds) for seconds, cells in pictures), **options)


# ---------------------------------------------------------------------------
# Which frames are read
# ---------------------------------------------------------------------------

def test_a_slide_that_stays_up_is_read_once():
    a = slide(1)

    shots = shots_of([(t, a) for t in range(0, 60, 2)])

    assert [(s.start, s.end) for s in shots] == [(0, 60)]


def test_each_new_slide_is_a_shot_of_its_own_from_when_it_appeared():
    a, b, c = slide(1), slide(2), slide(3)
    pictures = [(t, a) for t in range(0, 20, 2)] + [(t, b) for t in range(20, 50, 2)] + [(t, c) for t in range(50, 60, 2)]

    shots = shots_of(pictures, end=64.0)

    assert [(s.start, s.end) for s in shots] == [(0, 20), (20, 50), (50, 64.0)]


def test_the_frame_kept_is_the_last_of_the_shot_so_a_small_addition_is_read_with_it():
    a = slide(1)
    a_few_more_words = a.copy()
    a_few_more_words[76:79, 12:50] = 60
    pictures = [(0, a), (2, a), (4, a_few_more_words), (6, a_few_more_words), (8, slide(2)), (10, slide(2))]

    shots = shots_of(pictures)

    assert [s.frame for s in shots] == [6, 10]


def test_a_camera_tile_moving_in_the_corner_is_not_a_new_picture():
    a = slide(1)

    shots = shots_of([(t, with_camera(a, seed=t)) for t in range(0, 40, 2)])

    # It takes three looks to learn that the corner keeps moving.
    assert [(s.start, s.end, s.frame) for s in shots] == [(4, 40, 38)]


def test_a_new_slide_is_still_noticed_beside_a_moving_camera():
    a, b = slide(1), slide(2)
    pictures = [(t, with_camera(a, seed=t)) for t in range(0, 30, 2)] + [(t, with_camera(b, seed=t)) for t in range(30, 60, 2)]

    shots = shots_of(pictures)

    assert [s.start for s in shots] == [4, 30]


def test_people_on_camera_filling_the_frame_are_one_shot_not_hundreds():
    rng = np.random.default_rng(5)
    pictures = [(t, rng.integers(0, 255, size=(ROWS, COLS)).astype(np.uint8)) for t in range(0, 600, 2)]

    assert len(shots_of(pictures)) == 1


def test_slides_after_people_on_camera_are_a_new_picture_from_when_they_came_up():
    rng = np.random.default_rng(5)
    a = slide(1)
    pictures = [(t, rng.integers(0, 255, size=(ROWS, COLS)).astype(np.uint8)) for t in range(0, 60, 2)]
    pictures += [(t, a) for t in range(60, 120, 2)]

    shots = shots_of(pictures)

    # Noticed once the picture has been still for a few seconds, and timed from
    # when it came up. The camera before it had nothing that stayed put to read.
    assert [(s.start, s.frame) for s in shots] == [(60, 118)]


def test_a_part_that_stops_moving_is_not_a_new_picture_and_is_watched_again():
    a = slide(1)
    frozen = with_camera(a, seed=99)
    pictures = [(t, with_camera(a, seed=t)) for t in range(0, 20, 2)] + [(t, frozen) for t in range(20, 60, 2)]
    covered = frozen.copy()
    covered[70:88, 100:158] = 30          # later, something new where the camera was
    pictures += [(t, covered) for t in range(60, 80, 2)]

    shots = shots_of(pictures)

    assert [s.start for s in shots] == [4, 60]


def test_a_pointer_and_a_clock_are_not_a_new_picture():
    a = slide(1)
    pictures = []
    for t in range(0, 40, 2):
        cells = a.copy()
        cells[2:4, 150:156] = 20 + t          # a clock in one corner
        cells[40 + t:42 + t, t:t + 2] = 0     # a pointer crossing the slide
        pictures.append((t, cells))

    assert len(shots_of(pictures)) == 1


def test_a_picture_seen_only_in_passing_is_not_read():
    a, b = slide(1), slide(2)
    fade = ((a.astype(np.uint16) + b) // 2).astype(np.uint8)
    pictures = [(0, a), (2, a), (4, a), (6, fade), (8, b), (10, b), (12, b)]

    shots = shots_of(pictures)

    assert [s.start for s in shots] == [0, 8]


def test_over_the_limit_the_pictures_shown_longest_are_kept_in_order():
    lengths = [10, 40, 6, 30, 20]
    pictures, t = [], 0
    for index, length in enumerate(lengths):
        pictures += [(t + offset, slide(index)) for offset in range(0, length, 2)]
        t += length
    kept, dropped = [], []

    shots = shots_of(pictures, max_shots=3, keep=lambda frame: kept.append(frame) or frame, drop=dropped.append)

    assert [s.seconds for s in shots] == [40, 30, 20]
    assert [s.start for s in shots] == sorted(s.start for s in shots)
    # Never more than the limit on disk at once: what loses its place is given back.
    assert len(kept) - len(dropped) == 3
    assert {s.frame for s in shots} == set(kept) - set(dropped)


def test_two_slides_with_the_same_layout_and_different_words_are_two_pictures():
    watcher = Watcher()

    looks = enumerate((slide(1), slide(1), slide(2), slide(2)))

    assert [watcher.look(cells, seconds) for seconds, cells in looks] == [(0, False), None, (2, False), None]


def test_two_lines_changing_on_a_nearly_empty_slide_are_a_new_picture():
    a = np.full((ROWS, COLS), 245, dtype=np.uint8)
    b = a.copy()
    a[15:20, 12:60] = np.random.default_rng(1).integers(40, 200, size=(5, 48))
    b[15:20, 12:60] = np.random.default_rng(2).integers(40, 200, size=(5, 48))
    watcher = Watcher()

    assert [watcher.look(a, 0.0), watcher.look(b, 1.0)] == [(0.0, False), (1.0, False)]


# ---------------------------------------------------------------------------
# What was read, folded together
# ---------------------------------------------------------------------------

def test_readings_that_repeat_are_folded_and_one_that_grows_keeps_its_first_time():
    readings = [
        (10.0, "Roadmap\nShip the importer"),
        (20.0, "Roadmap\nShip the importer\nHire two engineers"),   # the slide built up
        (30.0, "Roadmap\nShip the importer\nHire two engineers"),   # nothing new
        (40.0, "Budget\nTravel is under plan"),
    ]

    assert settle(readings) == [
        (10.0, "Roadmap\nShip the importer\nHire two engineers"),
        (40.0, "Budget\nTravel is under plan"),
    ]


def test_a_reading_with_no_words_in_it_is_left_out():
    assert settle([(5.0, ""), (9.0, "a |\n7"), (12.0, "ee"), (20.0, "Quarterly review")]) == [(20.0, "Quarterly review")]


# ---------------------------------------------------------------------------
# Real files
# ---------------------------------------------------------------------------

def _picture(seed: int, width: int = 320, height: int = 180) -> np.ndarray:
    """A frame of blocks coarse enough to survive a small, lossy encode."""
    rng = np.random.default_rng(seed)
    image = np.full((height, width, 3), 240, dtype=np.uint8)
    for top in range(16, height - 24, 32):
        for left in range(16, width - 40, 16):
            if rng.random() < 0.6:
                image[top:top + 16, left:left + 12] = int(rng.integers(0, 120))
    return image


def _write_video(path: Path, seeds, seconds_each: int = 6, rate: int = 10, keyframe_every: int = 10) -> None:
    av = pytest.importorskip("av")
    with av.open(str(path), "w") as out:
        video = out.add_stream("mpeg4", rate=rate)
        video.width, video.height, video.pix_fmt = 320, 180, "yuv420p"
        video.codec_context.gop_size = keyframe_every
        index = 0
        for seed in seeds:
            image = _picture(seed)
            for _ in range(seconds_each * rate):
                frame = av.VideoFrame.from_ndarray(image, format="rgb24")
                frame.pts = index
                index += 1
                out.mux(video.encode(frame))
        out.mux(video.encode(None))


@pytest.mark.parametrize("name, keyframe_every, sparse", [
    ("slides.mp4", 10, False),     # a keyframe a second: only keyframes are decoded
    ("slides.mkv", 10, False),
    ("slides.avi", 10, False),
    ("slides.mp4", 600, True),     # one keyframe in the whole file: every frame is
])
def test_each_picture_in_a_real_video_is_written_once(tmp_path, name, keyframe_every, sparse):
    pytest.importorskip("av")
    path = tmp_path / name
    _write_video(path, seeds=[1, 2, 3], keyframe_every=keyframe_every)
    out = tmp_path / "frames"
    out.mkdir()

    assert video_frames.keyframes_are_sparse(path) is sparse
    shots = video_frames.write_shots(path, out, interval=1.0, max_shots=0)

    assert [round(s["start"]) for s in shots] == [0, 6, 12]
    assert sorted(p.name for p in out.iterdir()) == sorted(s["file"] for s in shots)
    from PIL import Image

    with Image.open(out / shots[0]["file"]) as image:
        assert image.size == (320, 180)


def test_the_limit_leaves_only_that_many_frames_on_disk(tmp_path):
    pytest.importorskip("av")
    path = tmp_path / "slides.mp4"
    _write_video(path, seeds=[1, 2, 3, 4], seconds_each=4)
    out = tmp_path / "frames"
    out.mkdir()

    shots = video_frames.write_shots(path, out, interval=1.0, max_shots=2)

    assert len(shots) == 2 and len(list(out.iterdir())) == 2


def test_a_recording_with_no_picture_has_no_shots(tmp_path):
    av = pytest.importorskip("av")
    from fractions import Fraction

    path = tmp_path / "call.mp4"
    with av.open(str(path), "w") as out:
        audio = out.add_stream("aac", rate=16000)
        tone = (0.2 * np.sin(2 * np.pi * 440 * np.arange(16000) / 16000)).astype(np.float32)
        source = av.AudioFrame.from_ndarray(tone.reshape(1, -1), format="flt", layout="mono")
        source.sample_rate, source.pts, source.time_base = 16000, 0, Fraction(1, 16000)
        resampler = av.AudioResampler(format=audio.codec_context.format.name, layout="mono", rate=16000)
        for frame in resampler.resample(source) + resampler.resample(None):
            out.mux(audio.encode(frame))
        out.mux(audio.encode(None))

    assert video_frames.write_shots(path, tmp_path, interval=1.0, max_shots=0) == []


def test_the_pictures_are_found_in_the_audio_helper_not_in_the_server(tmp_path, monkeypatch):
    """The video is decoded where a file that hangs or crashes the decoder cannot take the server with it."""
    pytest.importorskip("av")
    import config
    from services import extract_sandbox

    monkeypatch.setattr(config.settings, "extract_isolation", True)
    path = tmp_path / "slides.mp4"
    _write_video(path, seeds=[1, 2])
    out = tmp_path / "frames"
    out.mkdir()

    shots = extract_sandbox.run(
        "video_shots", path, lambda: pytest.fail("decoded in the server"),
        args={"out_dir": str(out), "interval": 1.0, "max_shots": 0}, kind="audio",
    )

    assert [round(s["start"]) for s in shots] == [0, 6]
    assert all((out / s["file"]).is_file() for s in shots)


# ---------------------------------------------------------------------------
# The extractor: into the transcript, or not at all
# ---------------------------------------------------------------------------

SEGMENTS = [
    {"start": 5.0, "end": 8.0, "text": "Launch moves to March."},
    {"start": 30.0, "end": 33.0, "text": "Dana sends the plan on Friday."},
    {"start": 250.0, "end": 253.0, "text": "Two more engineers."},
]


@pytest.fixture
def recording(tmp_path, monkeypatch):
    """A video whose speech is already 'transcribed', with screen reading turned on."""
    import config

    path = tmp_path / "review.mp4"
    path.write_bytes(b"not decoded: the transcriber and the frames are stand-ins")
    stand_in = SimpleNamespace(transcribe=lambda audio_path, language=None: audio_transcriber.TranscriptionResult(
        text="", segments=SEGMENTS, language="en", duration=253.0))
    monkeypatch.setattr(audio_transcriber, "get_transcriber", lambda **_: stand_in)
    monkeypatch.setattr(config.settings, "extract_isolation", False)  # the stand-ins live in this process
    monkeypatch.setattr(config.settings, "enable_screen_text", True)
    monkeypatch.setattr(config.settings, "data_dir", tmp_path / "data")
    return path


SPEECH_ONLY = {
    1: "[00:05] Launch moves to March.\n[00:30] Dana sends the plan on Friday.",
    2: "[04:10] Two more engineers.",
}


def _stand_in_frames(monkeypatch, shots):
    """write_shots that 'finds' these (start, end) shots and writes a file for each."""
    calls = []

    def write_shots(path, out_dir, *, interval, max_shots):
        calls.append(Path(out_dir))
        found = []
        for index, (start, end) in enumerate(shots):
            (Path(out_dir) / f"shot{index}.png").write_bytes(b"frame")
            found.append({"start": start, "end": end, "file": f"shot{index}.png"})
        return found

    monkeypatch.setattr(video_frames, "write_shots", write_shots)
    return calls


def test_what_was_on_screen_goes_into_the_transcript_where_it_appeared(recording, monkeypatch):
    folders = _stand_in_frames(monkeypatch, [(12.0, 200.0), (245.0, 253.0)])
    text = {"shot0.png": "Q3 roadmap\nShip the importer in March", "shot1.png": "Hiring plan\nPlatform team: two engineers"}
    monkeypatch.setattr(document_extractor, "get_available_engines", lambda: ["docling", "pytesseract"])
    engines = []

    def read_frames(self, folder, files, engine):
        engines.append(engine)
        return {name: text[name] for name in files}

    monkeypatch.setattr(DocumentExtractor, "_read_frames", read_frames)

    result = DocumentExtractor(enable_ocr=False).extract_text(recording)

    assert result.page_texts == {
        1: ("[00:05] Launch moves to March.\n\n"
            "On screen [00:12]:\nQ3 roadmap\nShip the importer in March\n\n"
            "[00:30] Dana sends the plan on Friday."),
        2: ("On screen [04:05]:\nHiring plan\nPlatform team: two engineers\n\n"
            "[04:10] Two more engineers."),
    }
    assert result.method == "whisper" and result.ocr_pages == [1, 2]
    # A frame is rendered text and there may be a hundred: Tesseract, not Docling.
    assert engines == ["pytesseract"]
    # The frames were on the data volume and are gone.
    assert folders and folders[0].parent == recording.parent / "data" / "tmp" and not folders[0].exists()


def test_a_transcript_that_plays_takes_only_the_speech_as_cues(recording, monkeypatch):
    from services.static_export import transcripts

    _stand_in_frames(monkeypatch, [(12.0, 200.0)])
    monkeypatch.setattr(document_extractor, "get_available_engines", lambda: ["pytesseract"])
    monkeypatch.setattr(DocumentExtractor, "_read_frames", lambda self, folder, files, engine: {
        name: "Q3 roadmap\n[09:99] Ship the importer" for name in files})

    page = DocumentExtractor(enable_ocr=False).extract_text(recording).page_texts[1]

    cues = transcripts.cues([{"id": "p1", "page": 1, "text": page}], limit=0)
    assert [c["text"] for c in cues] == ["Launch moves to March.", "Dana sends the plan on Friday."]
    # A search hit on the slide still has a time to open the recording at.
    assert "On screen [00:12]:" in page


def test_with_no_ocr_engine_and_no_vision_model_the_recording_is_transcribed_as_before(recording, monkeypatch, caplog):
    monkeypatch.setattr(document_extractor, "get_available_engines", lambda: [])
    monkeypatch.setattr(video_frames, "write_shots", lambda *a, **k: pytest.fail("the picture must not be decoded"))

    with caplog.at_level("INFO"):
        result = DocumentExtractor(enable_ocr=False, vision_ocr_provider="none").extract_text(recording)

    assert result.page_texts == SPEECH_ONLY
    assert result.ocr_pages == []
    assert "no OCR engine and no vision model" in caplog.text


def test_turned_off_the_picture_is_never_looked_at(recording, monkeypatch):
    import config

    monkeypatch.setattr(config.settings, "enable_screen_text", False)
    monkeypatch.setattr(DocumentExtractor, "_screen_text", lambda self, path: pytest.fail("turned off"))

    assert DocumentExtractor(enable_ocr=False).extract_text(recording).page_texts == SPEECH_ONLY


def test_a_sound_recording_has_no_picture_to_look_at(recording, monkeypatch):
    sound = recording.with_suffix(".mp3")
    sound.write_bytes(b"stand-in")
    monkeypatch.setattr(DocumentExtractor, "_screen_text", lambda self, path: pytest.fail("no picture"))

    assert DocumentExtractor(enable_ocr=False).extract_text(sound).page_texts == SPEECH_ONLY


def test_a_picture_that_cannot_be_decoded_still_leaves_the_transcript(recording, monkeypatch, caplog):
    monkeypatch.setattr(document_extractor, "get_available_engines", lambda: ["pytesseract"])

    def broken(*args, **kwargs):
        raise ValueError("no decoder for this picture")

    monkeypatch.setattr(video_frames, "write_shots", broken)

    result = DocumentExtractor(enable_ocr=False).extract_text(recording)

    assert result.page_texts == SPEECH_ONLY
    assert "Its speech is indexed" in caplog.text
    assert not list((recording.parent / "data" / "tmp").iterdir())


def test_a_vision_model_reads_the_frames_and_local_ocr_takes_over_if_it_fails(recording, monkeypatch):
    _stand_in_frames(monkeypatch, [(12.0, 100.0), (120.0, 200.0), (245.0, 253.0)])
    monkeypatch.setattr(document_extractor, "get_available_engines", lambda: ["pytesseract"])
    asked = []

    class Vision:
        def describe_screen(self, path):
            asked.append(Path(path).name)
            if len(asked) == 2:
                raise RuntimeError("model endpoint unreachable")
            return "Budget review\nCloud spending is over plan"

    monkeypatch.setattr(DocumentExtractor, "_get_vision_ocr_engine", lambda self: Vision())
    monkeypatch.setattr(DocumentExtractor, "_read_frames", lambda self, folder, files, engine: {
        name: f"Read locally from {name}\nby Tesseract" for name in files})

    result = DocumentExtractor(enable_ocr=False).extract_text(recording)

    assert asked == ["shot0.png", "shot1.png"]  # not asked again after it failed
    assert "On screen [00:12]:\nBudget review" in result.page_texts[1]
    assert "On screen [02:00]:\nRead locally from shot1.png" in result.page_texts[1]
    assert "On screen [04:05]:\nRead locally from shot2.png" in result.page_texts[2]


def test_frames_are_read_several_at_once_with_one_tesseract_thread_each(tmp_path, monkeypatch):
    import os
    import threading

    monkeypatch.setenv("OMP_THREAD_LIMIT", "3")
    seen = []
    together = threading.Barrier(2, timeout=10)

    def local_ocr_here(self, path, pages=None, engine=None):
        seen.append((path.name, engine, os.environ.get("OMP_THREAD_LIMIT")))
        together.wait()  # passes only if two frames are being read at the same moment
        return {1: f"text of {path.name}"}

    monkeypatch.setattr(DocumentExtractor, "_local_ocr_here", local_ocr_here)

    read = DocumentExtractor(enable_ocr=False)._read_frames_here(tmp_path, ["a.png", "b.png"], "pytesseract", workers=2)

    assert read == {"a.png": "text of a.png", "b.png": "text of b.png"}
    assert sorted(seen) == [("a.png", "pytesseract", "1"), ("b.png", "pytesseract", "1")]
    assert os.environ["OMP_THREAD_LIMIT"] == "3"


def test_a_vision_model_that_sees_nothing_to_read_adds_nothing(recording, monkeypatch):
    from services.ocr_engine import VisionOCREngine

    _stand_in_frames(monkeypatch, [(12.0, 100.0)])
    provider = SimpleNamespace(complete_with_image=lambda **_: {"text": "NONE"})
    engine = VisionOCREngine(provider=provider, model="stand-in")
    monkeypatch.setattr(DocumentExtractor, "_get_vision_ocr_engine", lambda self: engine)
    monkeypatch.setattr(VisionOCREngine, "_describe", lambda self, data, **_: "NONE.")

    assert DocumentExtractor(enable_ocr=False).extract_text(recording).page_texts == SPEECH_ONLY


def test_a_silent_screen_recording_is_indexed_by_what_it_shows(recording, monkeypatch):
    silent = SimpleNamespace(transcribe=lambda audio_path, language=None: audio_transcriber.TranscriptionResult(
        text="", segments=[], language="en", duration=60.0))
    monkeypatch.setattr(audio_transcriber, "get_transcriber", lambda **_: silent)
    _stand_in_frames(monkeypatch, [(0.0, 60.0)])
    monkeypatch.setattr(document_extractor, "get_available_engines", lambda: ["pytesseract"])
    monkeypatch.setattr(DocumentExtractor, "_read_frames", lambda self, folder, files, engine: {
        name: "Release checklist\nTag the build" for name in files})

    result = DocumentExtractor(enable_ocr=False).extract_text(recording)

    assert result.page_texts == {1: "On screen [00:00]:\nRelease checklist\nTag the build"}


def test_text_read_off_the_screen_is_scanned_like_text_in_an_image(recording, monkeypatch):
    _stand_in_frames(monkeypatch, [(12.0, 100.0)])
    monkeypatch.setattr(document_extractor, "get_available_engines", lambda: ["pytesseract"])
    monkeypatch.setattr(DocumentExtractor, "_read_frames", lambda self, folder, files, engine: {
        name: "Quarterly review\nSlide two" for name in files})
    scanned = []
    monkeypatch.setattr(DocumentExtractor, "_scan_injection",
                        lambda self, result, path: scanned.append(sorted(result.page_texts)) or {})

    DocumentExtractor(enable_ocr=False).extract_text(recording)

    assert scanned == [[1, 2]]


def test_without_the_audio_extras_a_recording_is_refused_as_before(recording, monkeypatch):
    """The slim image: no faster-whisper and no PyAV. Screen reading changes nothing there."""
    monkeypatch.undo()
    import config

    monkeypatch.setattr(config.settings, "extract_isolation", False)
    monkeypatch.setattr(config.settings, "enable_screen_text", True)
    monkeypatch.setattr(audio_transcriber, "_transcriber_instance", None)
    monkeypatch.setitem(sys.modules, "faster_whisper", None)  # importing it raises ImportError
    monkeypatch.setattr(DocumentExtractor, "_screen_text", lambda self, path: pytest.fail("refused before this"))

    with pytest.raises(RuntimeError, match="requires the optional audio extras"):
        DocumentExtractor(enable_ocr=False).extract_text(recording)


def test_real_frames_are_read_by_tesseract(tmp_path, monkeypatch):
    """The whole path on a real file, where PyAV and Tesseract are installed (the full image, CI)."""
    av = pytest.importorskip("av")
    from PIL import Image, ImageDraw, ImageFont

    from services.ocr_engine import get_available_engines

    if "pytesseract" not in get_available_engines():
        pytest.skip("Tesseract is not installed")
    try:
        font = ImageFont.load_default(size=44)
    except (TypeError, OSError):
        pytest.skip("this Pillow has no scalable built-in font")
    import config

    monkeypatch.setattr(config.settings, "data_dir", tmp_path / "data")
    path = tmp_path / "slides.mp4"
    with av.open(str(path), "w") as out:
        video = out.add_stream("mpeg4", rate=5)
        video.width, video.height, video.pix_fmt = 1280, 720, "yuv420p"
        video.codec_context.gop_size = 5
        video.bit_rate = 4_000_000
        index = 0
        for lines in (["Quarterly review", "Importer ships in March"], ["Hiring plan", "Two platform engineers"]):
            image = Image.new("RGB", (1280, 720), (250, 250, 247))
            draw = ImageDraw.Draw(image)
            for row, line in enumerate(lines):
                draw.text((100, 120 + row * 140), line, font=font, fill=(20, 24, 32))
            for _ in range(8 * 5):
                frame = av.VideoFrame.from_image(image)
                frame.pts = index
                index += 1
                out.mux(video.encode(frame))
        out.mux(video.encode(None))

    read = DocumentExtractor(enable_ocr=False)._screen_text(path)

    assert [round(seconds) for seconds, _ in read] == [0, 8]
    assert "Importer ships in March" in read[0][1]
    assert "Two platform engineers" in read[1][1]


# ---------------------------------------------------------------------------
# What the footer says
# ---------------------------------------------------------------------------

@pytest.fixture
def transcription_works(monkeypatch):
    from config import settings

    monkeypatch.setattr(settings, "enable_transcription", True)
    monkeypatch.setattr(feature_status, "find_spec", lambda name: object())
    monkeypatch.setattr(audio_transcriber, "model_on_disk", lambda size: True)
    return settings


def test_the_footer_says_the_screen_is_not_read_until_it_is_turned_on(transcription_works, monkeypatch):
    monkeypatch.setattr(transcription_works, "enable_screen_text", False)

    report = feature_status._transcription()

    assert report["state"] == feature_status.ON and "What appears on screen is not read" in report["detail"]


def test_the_footer_names_what_reads_the_screen(transcription_works, monkeypatch):
    import services.ocr_engine as ocr_engine

    monkeypatch.setattr(transcription_works, "enable_screen_text", True)
    monkeypatch.setattr(transcription_works, "vision_ocr_provider", "none")
    monkeypatch.setattr(ocr_engine, "get_available_engines", lambda: ["pytesseract"])

    report = feature_status._transcription()

    assert report["state"] == feature_status.ON and "read too, with Tesseract" in report["detail"]


def test_the_footer_says_so_when_the_screen_is_wanted_and_nothing_can_read_it(transcription_works, monkeypatch):
    import services.ocr_engine as ocr_engine

    monkeypatch.setattr(transcription_works, "enable_screen_text", True)
    monkeypatch.setattr(transcription_works, "vision_ocr_provider", "none")
    monkeypatch.setattr(ocr_engine, "get_available_engines", lambda: [])

    report = feature_status._transcription()

    assert report["state"] == feature_status.LIMITED
    assert "only the speech is indexed" in report["detail"] and "Settings" in report["fix"]
