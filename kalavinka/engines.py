"""
engines.py — collectors: locate an engine's render and declare its timing.

PURPOSE
    Every synthesiser writes its output somewhere and begins that output at
    some moment of its own reckoning.  The collectors encode those two facts
    per engine so that the manifest need only say *which* engine, and the
    conformance stage receives a Stem with an honest ``implicit_start``.

DESIGN
    A collector is a small class with two duties: ``locate`` (resolve the
    manifest's ``source`` — path or glob — to one file, preferring the most
    recently modified) and ``timing`` (return the seconds of render that
    precede the arrangement's intended sample zero).  ``Stem`` is the
    product: a frozen record of the file and its measured properties, read
    with the standard-library ``wave`` module where possible and ffprobe
    otherwise (some engines emit WAVE_FORMAT_EXTENSIBLE or 32-bit float,
    which ``wave`` declines).

    Timing conventions, as observed (verify per engine on first use):

        utau       Renders the UST from its first note.  If the UST begins
                   with a rest of the right length, silence is emitted and
                   the file starts at project time zero; if the tuner deleted
                   the leading rest, the file starts at the first sung note
                   and ``lead_in_seconds`` must be negative (pad) by the
                   rest's length.  Sample rate follows the voicebank
                   (commonly 44.1 kHz), 16-bit mono.
        openutau   Exports from project start; 44.1 kHz by default.
        synthv     "Export" renders from bar 1; rate selectable (44.1/48 kHz);
                   "export per track" yields one file per track.
        vocaloid   V6 exports from project start; 44.1/48 kHz.
        voicepeak  Speech: no timeline.  Output begins at the first phoneme
                   (plus any leading pause the text specifies).  The cue in
                   the manifest is the whole of its placement.
        talqu      As voicepeak.
        generic    Any WAV; timing entirely from the manifest.

SOURCES
    UTAU: resampler/wavtool contract — OpenUtau wiki, "Resamplers";
        UTAU manual (Ameya/Ayame), section on UST leading rests.
    Synthesizer V Studio manual, "Exporting audio".
    VOICEPEAK manual, "Command line" (the CLI writes a single WAV per call).
    WAVE format: Microsoft RIFF/WAVE spec; ``wave`` module docs
        https://docs.python.org/3/library/wave.html
"""

from __future__ import annotations

import glob
import json
import subprocess
import wave
from dataclasses import dataclass
from pathlib import Path

from .manifest import Layer


class CollectError(FileNotFoundError):
    """Raised when a layer's source cannot be resolved to a readable WAV."""


@dataclass(frozen=True)
class Stem:
    """
    A located render, measured.

    Attributes
    ----------
    layer : Layer
        The manifest entry that led here.
    path : Path
        The resolved file.
    sample_rate, channels, bit_depth : int
        As found in the file — *not* the project contract.
    duration_seconds : float
        Length of the file as rendered.
    implicit_start : float
        Seconds of the file that precede the intended sample zero (positive
        → trim; negative → pad).  Sum of the engine's convention and the
        manifest's ``lead_in_seconds``.
    """

    layer: Layer
    path: Path
    sample_rate: int
    channels: int
    bit_depth: int
    duration_seconds: float
    implicit_start: float


# ---------------------------------------------------------------------------
# File measurement
# ---------------------------------------------------------------------------


def probe_wav(path: Path) -> tuple[int, int, int, float]:
    """
    Return (sample_rate, channels, bit_depth, duration_seconds) for a WAV.

    Tries the standard-library ``wave`` first — it is fast and dependency-
    free — and falls back to ffprobe for formats it refuses (extensible
    headers, float PCM), which SynthV and Vocaloid can both emit.
    """
    try:
        with wave.open(str(path), "rb") as handle:
            rate = handle.getframerate()
            channels = handle.getnchannels()
            width = handle.getsampwidth() * 8
            frames = handle.getnframes()
            return rate, channels, width, frames / rate
    except wave.Error:
        pass  # fall through to ffprobe

    command = [
        "ffprobe", "-v", "error", "-select_streams", "a:0",
        "-show_entries", "stream=sample_rate,channels,bits_per_sample,duration",
        "-of", "json", str(path),
    ]
    try:
        result = subprocess.run(command, capture_output=True, text=True, check=True)
    except (OSError, subprocess.CalledProcessError) as error:
        raise CollectError(f"cannot read {path}: {error}") from error
    stream = json.loads(result.stdout)["streams"][0]
    # bits_per_sample is 0 for float PCM; report 32 so the contract logic
    # treats it as "wider than anything we would keep".
    width = int(stream.get("bits_per_sample") or 32)
    return int(stream["sample_rate"]), int(stream["channels"]), width, float(stream["duration"])


# ---------------------------------------------------------------------------
# Collectors
# ---------------------------------------------------------------------------


class Collector:
    """
    Base collector: glob-resolve the source, measure it, apply timing.

    Subclasses override ``engine_lead_in`` when the engine's render does not
    begin at the arrangement's intended sample zero by convention.
    """

    engine: str = "generic"

    def engine_lead_in(self, layer: Layer, path: Path) -> float:
        """Seconds of engine-conventional lead-in before the cue point."""
        return 0.0

    def locate(self, layer: Layer, base_dir: Path | None = None) -> Path:
        """
        Resolve ``layer.source`` to one existing file.

        Relative sources are resolved against ``base_dir`` (the manifest's
        directory).  A glob yields its newest match, so an engine that
        stamps versions into filenames needs no manifest edit per render.
        """
        source = Path(layer.source)
        if not source.is_absolute() and base_dir is not None:
            source = base_dir / source
        matches = [Path(match) for match in glob.glob(str(source))]
        if not matches:
            raise CollectError(f"layer '{layer.name}': no file matches {source}")
        # Newest by modification time: the render just made is the one meant.
        newest = max(matches, key=lambda candidate: candidate.stat().st_mtime)
        return newest

    def collect(self, layer: Layer, base_dir: Path | None = None) -> Stem:
        """Locate, measure, and stamp timing onto a Stem."""
        path = self.locate(layer, base_dir)
        rate, channels, width, duration = probe_wav(path)
        implicit_start = self.engine_lead_in(layer, path) + layer.lead_in_seconds
        return Stem(
            layer=layer,
            path=path,
            sample_rate=rate,
            channels=channels,
            bit_depth=width,
            duration_seconds=duration,
            implicit_start=implicit_start,
        )


class UtauCollector(Collector):
    """UTAU: renders from the first UST note; see module docstring."""

    engine = "utau"
    # No engine-level lead-in: whether the leading rest was kept is a fact
    # about the UST, not the engine, and lives in the manifest's
    # lead_in_seconds.  The class exists so that the engine name resolves
    # and so that UTAU-specific rules (e.g. resampler-dependent latency)
    # have a home when they are measured.


class OpenUtauCollector(Collector):
    """OpenUtau: exports from project start."""

    engine = "openutau"


class SynthVCollector(Collector):
    """Synthesizer V Studio 1/2: exports from bar 1."""

    engine = "synthv"


class VocaloidCollector(Collector):
    """Vocaloid 6: exports from project start."""

    engine = "vocaloid"


class SpeechCollector(Collector):
    """
    Speech engines (VOICEPEAK, TALQu): no timeline; placement is the cue.

    The render begins at its first phoneme, so the engine lead-in is zero
    and the manifest's cue is the whole of the placement.  A ``lead_in``
    may still be given to shave a leading pause the text incurred.
    """

    engine = "voicepeak"


class TalquCollector(SpeechCollector):
    """TALQu: as VOICEPEAK for transport purposes."""

    engine = "talqu"


# Registry mapping manifest engine names to collector instances.
COLLECTORS: dict[str, Collector] = {
    collector.engine: collector
    for collector in (
        Collector(),
        UtauCollector(),
        OpenUtauCollector(),
        SynthVCollector(),
        VocaloidCollector(),
        SpeechCollector(),
        TalquCollector(),
    )
}


def collect(layer: Layer, base_dir: Path | None = None) -> Stem:
    """Dispatch a layer to its engine's collector."""
    try:
        collector = COLLECTORS[layer.engine]
    except KeyError:  # manifest.load already validated; defensive only
        raise CollectError(f"no collector for engine '{layer.engine}'") from None
    return collector.collect(layer, base_dir)
