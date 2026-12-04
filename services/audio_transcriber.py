"""Local audio transcription via faster-whisper.

Used to turn meeting recordings (or any supported audio file) into text
so they can flow through the normal document indexing pipeline.

The Whisper model is heavy to load (hundreds of MB) and slow to initialize,
so it is lazy-loaded on first use and kept in-process for subsequent calls.
"""

from pathlib import Path
from typing import Dict, List, Optional, Tuple
import logging
import threading
import time

logger = logging.getLogger(__name__)

# Video containers are listed too: only their audio track is decoded and
# transcribed, so what appears on screen is not read. .ts is left out on purpose,
# because in a source collection it means TypeScript, not an MPEG transport stream.
AUDIO_EXTENSIONS = {
    ".mp3", ".wav", ".m4a", ".aac", ".wma", ".opus", ".ogg", ".flac", ".mpga",
    ".mp4", ".m4v", ".mov", ".mkv", ".webm", ".avi", ".wmv", ".mpeg",
}


def whisper_download_dir() -> Path:
    """Where Whisper downloads land: under the data volume, the one place the
    service user can write in the image, so a model fetched once survives
    container recreation with the data directory."""
    from config import settings
    return Path(settings.data_dir) / "models" / "whisper"


def model_on_disk(model_size: str) -> bool:
    """Whether the model can load right now with no network at all."""
    if Path(model_size).is_dir():
        return True
    from faster_whisper.utils import download_model

    for cache_dir in (None, str(whisper_download_dir())):
        try:
            download_model(model_size, local_files_only=True, cache_dir=cache_dir)
            return True
        except Exception:  # noqa: BLE001 - not here, or not a model name at all
            continue
    return False


class TranscriptionModelUnavailable(RuntimeError):
    """The speech model is not on this machine and could not be fetched."""


class TranscriptionResult:
    """Transcript plus segment-level timing from Whisper."""

    def __init__(self, text: str, segments: List[Dict], language: str, duration: float):
        self.text = text
        self.segments = segments
        self.language = language
        self.duration = duration


class AudioTranscriber:
    """Lazy-loaded faster-whisper wrapper.

    One instance is expected per process. The model is loaded on first
    transcribe() call; subsequent calls reuse it.
    """

    # A blocked download can take 20 s to give up. A folder of recordings should
    # not pay that for every file.
    RETRY_AFTER_SECONDS = 60.0

    # Whisper works through a recording thirty seconds at a time, but before
    # the first of them faster-whisper runs voice detection and feature
    # extraction over everything it is handed: about 70 MB for each minute,
    # 4.3 GB for an hour, which the audio helper's memory limit refuses. So a
    # long recording is handed over in pieces of about PIECE_SECONDS, each cut
    # at the quietest half second within CUT_SEARCH_SECONDS of where it would
    # fall, and the times are put back afterwards. What is left at the end
    # goes with the last piece until it is half a piece long, so a recording
    # under fifteen minutes is transcribed in one go, as before.
    SAMPLE_RATE = 16000
    PIECE_SECONDS = 600
    CUT_SEARCH_SECONDS = 30

    def __init__(
        self,
        model_size: str = "base",
        device: str = "auto",
        compute_type: str = "auto",
    ):
        from services.compute_device import whisper_plan

        self.model_size = model_size
        # As asked (get_transcriber matches on these), then as resolved: "auto"
        # becomes cuda on a GPU CTranslate2 can use, else cpu.
        self.requested = (device, compute_type)
        self.device, self.compute_type = whisper_plan(device, compute_type)
        self._model = None
        self._load_lock = threading.Lock()
        self._load_error: Optional[TranscriptionModelUnavailable] = None
        self._retry_at = 0.0

    def _ensure_loaded(self):
        if self._model is not None:
            return
        with self._load_lock:
            if self._model is not None:
                return
            if self._load_error is not None and time.monotonic() < self._retry_at:
                raise self._load_error.with_traceback(None)
            try:
                from faster_whisper import WhisperModel
            except ImportError as e:
                raise RuntimeError(
                    "Audio transcription requires the optional audio extras. "
                    "Run `pip install -r requirements-audio.txt` (or `pip install faster-whisper`)."
                ) from e

            logger.info(
                f"Loading Whisper model '{self.model_size}' "
                f"(device={self.device}, compute_type={self.compute_type})"
            )
            if self.device == "cuda":
                from services.compute_device import prepare_cuda_libraries

                prepare_cuda_libraries()
            self._model = self._load_model(WhisperModel)
            self._load_error = None
            logger.info("Whisper model loaded")

    def _load_model(self, whisper_model):
        """The model from disk if it is here, or else from the hub."""
        from huggingface_hub.utils import LocalEntryNotFoundError

        options = {"device": self.device, "compute_type": self.compute_type}
        downloads = whisper_download_dir()
        # A copy baked into the image or pre-seeded in HF_HOME, then an earlier
        # download. Neither touches the network. HF_HOME is read-only to the
        # service user in the image, so a download may never aim there.
        for download_root in (None, str(downloads)):
            try:
                return whisper_model(self.model_size, local_files_only=True,
                                     download_root=download_root, **options)
            except LocalEntryNotFoundError:
                continue
        try:
            return whisper_model(self.model_size, download_root=str(downloads), **options)
        except Exception as e:
            logger.warning(f"Could not download Whisper model '{self.model_size}': {e}")
            self._load_error = TranscriptionModelUnavailable(
                f"Recordings cannot be transcribed: the Whisper speech model '{self.model_size}' is not on "
                f"this server and could not be downloaded. Other kinds of source are not affected. Use the "
                f"full Clio image, which includes the 'base' model, or copy the model into {downloads} from "
                f"a connected machine (see docs/AIRGAP.md)."
            )
            self._retry_at = time.monotonic() + self.RETRY_AFTER_SECONDS
            raise self._load_error from e

    def transcribe(
        self,
        audio_path: Path,
        language: Optional[str] = None,
        vad_filter: bool = True,
    ) -> TranscriptionResult:
        """Transcribe an audio file to text with segment timestamps.

        Args:
            audio_path: Path to an audio or video file (see AUDIO_EXTENSIONS).
            language: Optional language hint (e.g. "en"). None = auto-detect.
            vad_filter: Drop silent gaps via voice-activity detection.
        """
        try:
            return self._transcribe(audio_path, language, vad_filter)
        except RuntimeError as e:
            from services.compute_device import looks_like_gpu_failure

            if self.device != "cuda" or not looks_like_gpu_failure(e):
                raise
            # CTranslate2 opens cuBLAS and cuDNN at the first run, not the load,
            # so a GPU whose libraries are missing (or whose memory is taken)
            # fails here. The CPU is slower, not wrong: this recording and the
            # rest go there.
            logger.warning(f"Whisper could not run on the GPU, so recordings are transcribed on the CPU: {e}")
            with self._load_lock:
                self.device, self.compute_type = "cpu", "int8"
                self._model = None
            return self._transcribe(audio_path, language, vad_filter)

    def _transcribe(self, audio_path: Path, language: Optional[str], vad_filter: bool) -> TranscriptionResult:
        self._ensure_loaded()

        logger.info(f"Transcribing audio: {audio_path.name}")
        audio = self._decode(audio_path)
        pieces = self._pieces(audio)

        segments: List[Dict] = []
        text_parts: List[str] = []
        heard = language
        for start, end in pieces:
            offset = start / self.SAMPLE_RATE
            # With no language given, the first piece with speech in it decides
            # for the rest, as the start of the recording did when it was whole.
            segments_gen, info = self._model.transcribe(
                audio[start:end],
                language=heard,
                vad_filter=vad_filter,
                beam_size=5,
            )
            spoken = False
            for seg in segments_gen:
                spoken = True
                segments.append(
                    {
                        "start": seg.start + offset,
                        "end": seg.end + offset,
                        "text": seg.text.strip(),
                    }
                )
                text_parts.append(seg.text.strip())
            if spoken and heard is None:
                heard = info.language

        full_text = "\n".join(t for t in text_parts if t)
        detected = heard or info.language
        duration = len(audio) / self.SAMPLE_RATE

        logger.info(
            f"Transcribed {audio_path.name}: {len(segments)} segments, "
            f"{len(full_text)} chars, language={detected}, duration={duration:.1f}s"
            + (f", in {len(pieces)} pieces" if len(pieces) > 1 else "")
        )

        return TranscriptionResult(
            text=full_text,
            segments=segments,
            language=detected,
            duration=duration,
        )

    def _decode(self, audio_path: Path):
        """The sound of a recording as Whisper takes it: mono, 16 kHz, one float per sample."""
        from faster_whisper.audio import decode_audio

        return decode_audio(str(audio_path), sampling_rate=self.SAMPLE_RATE)

    def _pieces(self, audio) -> List[Tuple[int, int]]:
        """Where to cut a recording, as ``(first sample, one past the last)`` for each piece."""
        import numpy as np

        piece = int(self.PIECE_SECONDS * self.SAMPLE_RATE)
        search = int(self.CUT_SEARCH_SECONDS * self.SAMPLE_RATE)
        window = max(1, self.SAMPLE_RATE // 2)
        cuts = [0]
        while len(audio) - cuts[-1] > piece * 1.5:
            low = cuts[-1] + piece - search
            # The quietest half second near the mark, so no word is cut in two.
            power = np.cumsum(np.square(audio[low:low + 2 * search], dtype=np.float64))
            energy = power[window:] - power[:-window]
            cuts.append(low + int(np.argmin(energy)) + window // 2)
        cuts.append(len(audio))
        return list(zip(cuts, cuts[1:]))


_transcriber_instance: Optional[AudioTranscriber] = None
_instance_lock = threading.Lock()


def get_transcriber(
    model_size: str = "base",
    device: str = "auto",
    compute_type: str = "auto",
) -> AudioTranscriber:
    """Return the process-wide AudioTranscriber for this model.

    A different model, device or compute type replaces it, so a model chosen
    in Settings is the one the next recording uses.
    """
    global _transcriber_instance

    def _matches(instance: Optional[AudioTranscriber]) -> bool:
        return instance is not None and (instance.model_size, instance.requested) == (
            model_size, (device, compute_type))

    if _matches(_transcriber_instance):
        return _transcriber_instance
    with _instance_lock:
        if not _matches(_transcriber_instance):
            _transcriber_instance = AudioTranscriber(
                model_size=model_size,
                device=device,
                compute_type=compute_type,
            )
        return _transcriber_instance


def is_audio_file(file_path: Path) -> bool:
    return file_path.suffix.lower() in AUDIO_EXTENSIONS


def format_transcript_with_timestamps(result: TranscriptionResult) -> str:
    """Render a transcript with [mm:ss] prefixes per segment.

    Useful when the transcript is indexed as a document — the timestamps
    give retrieved passages a natural anchor back into the original audio.
    """
    lines: List[str] = []
    for seg in result.segments:
        mm = int(seg["start"] // 60)
        ss = int(seg["start"] % 60)
        lines.append(f"[{mm:02d}:{ss:02d}] {seg['text']}")
    return "\n".join(lines)
