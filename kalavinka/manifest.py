"""
manifest.py — the canonical description of a song's vocal layers.

PURPOSE
    To hold, in one TOML document per song, everything the transport layer
    must know that the engines themselves will not tell it: the tempo of the
    arrangement, the audio contract of the Live Set, and for each layer the
    engine of origin, where its render is to be found, and where in the
    arrangement it belongs.

DESIGN
    Dataclasses only — no schema library — so that the document stays
    legible to the person who must maintain it at two in the morning.
    TOML is read with the standard-library ``tomllib`` (Python ≥ 3.11), so
    the package carries no dependency for parsing.  Validation is performed
    at load time and errors are raised with the offending layer named.

    The manifest is deliberately ignorant of *tuning* (flags, vocal modes,
    pitch curves): those belong to the engine project files and to the
    recipe library.  This document describes transport, not performance.

SOURCES
    TOML v1.0.0 specification: https://toml.io/en/v1.0.0
    Python tomllib: https://docs.python.org/3/library/tomllib.html

EXAMPLE (see examples/machine_love.toml for the full form)

    [song]
    title       = "Machine Love"
    tempo_bpm   = 176.0
    time_sig    = [4, 4]

    [audio]
    sample_rate = 48000
    bit_depth   = 24
    channels    = 2

    [[layer]]
    name    = "Teto UTAU verse"
    engine  = "utau"
    source  = "C:/Render/utau/machine_love_verse.wav"
    cue     = "1.1.1"          # bar.beat.tick — arrangement position of sample zero
    color   = 12
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

# Engines the collectors know.  Kept here rather than in engines.py so that
# a manifest can be validated without importing the collector machinery.
KNOWN_ENGINES = frozenset(
    {"utau", "openutau", "synthv", "vocaloid", "voicepeak", "talqu", "generic"}
)


class ManifestError(ValueError):
    """Raised when a manifest is malformed; the message names the fault."""


@dataclass(frozen=True)
class Song:
    """The arrangement-level facts: title, tempo, and metre."""

    title: str
    tempo_bpm: float
    time_sig: tuple[int, int] = (4, 4)

    @property
    def beats_per_bar(self) -> int:
        """Beats per bar as Live counts them: the numerator of the metre."""
        return self.time_sig[0]


@dataclass(frozen=True)
class AudioContract:
    """The format every stem must wear before it may enter the set."""

    sample_rate: int = 48000
    bit_depth: int = 24
    channels: int = 2

    @property
    def ffmpeg_codec(self) -> str:
        """The PCM codec name ffmpeg uses for this bit depth (little-endian)."""
        # ffmpeg names PCM codecs by width and endianness; only these three
        # widths are sensible for a DAW stem.
        return {16: "pcm_s16le", 24: "pcm_s24le", 32: "pcm_s32le"}[self.bit_depth]


@dataclass(frozen=True)
class Layer:
    """
    One vocal layer: one engine render, destined for one Live track.

    Attributes
    ----------
    name : str
        The track name in Live.  Also the idempotency key: re-running the
        injector replaces the clip on an existing track of this name.
    engine : str
        One of KNOWN_ENGINES.  Selects the collector and its timing rule.
    source : str
        Path (or glob) to the engine's rendered WAV.  A glob resolves to the
        most recently modified match, so an engine that stamps versions into
        filenames needs no manifest edit between renders.
    cue : str
        Arrangement position of the stem's *intended* sample zero, in Live's
        bar.beat.tick notation, one-based (``"1.1.1"`` is the start of the
        set).  Engines that render from project start use ``"1.1.1"``;
        speech engines, which know nothing of the timeline, take the cue at
        which the line should begin.
    lead_in_seconds : float
        Seconds of the render that precede its intended sample zero.  Positive
        values are trimmed; negative values are padded with silence.  Used
        when an engine's render does not begin at project start.
    gain_db : float
        Static gain applied during conformance, for level-matching engines
        whose outputs differ wildly (UTAU stock resampler is notably hot).
    color : int
        Live colour index (0–69 in Live 12) for the track and clip.
    """

    name: str
    engine: str
    source: str
    cue: str = "1.1.1"
    lead_in_seconds: float = 0.0
    gain_db: float = 0.0
    color: int = 0


@dataclass(frozen=True)
class Manifest:
    """The whole document: song, audio contract, and ordered layers."""

    song: Song
    audio: AudioContract
    layers: tuple[Layer, ...] = field(default_factory=tuple)
    path: Path | None = None

    def layer_names(self) -> list[str]:
        """Track names in manifest order — the order they appear in Live."""
        return [layer.name for layer in self.layers]


# ---------------------------------------------------------------------------
# Loading and validation
# ---------------------------------------------------------------------------


def load(path: str | Path) -> Manifest:
    """
    Read and validate a manifest TOML file.

    Raises ManifestError with a specific message rather than letting a
    KeyError escape, because the person reading the traceback is the same
    person who must fix the TOML.
    """
    path = Path(path)
    with path.open("rb") as handle:
        raw = tomllib.load(handle)

    try:
        song_raw = raw["song"]
        song = Song(
            title=str(song_raw["title"]),
            tempo_bpm=float(song_raw["tempo_bpm"]),
            time_sig=tuple(song_raw.get("time_sig", (4, 4))),  # type: ignore[arg-type]
        )
    except KeyError as missing:
        raise ManifestError(f"[song] lacks required key {missing}") from None

    audio_raw = raw.get("audio", {})
    audio = AudioContract(
        sample_rate=int(audio_raw.get("sample_rate", 48000)),
        bit_depth=int(audio_raw.get("bit_depth", 24)),
        channels=int(audio_raw.get("channels", 2)),
    )
    if audio.bit_depth not in (16, 24, 32):
        raise ManifestError(f"[audio] bit_depth must be 16, 24 or 32, not {audio.bit_depth}")
    if audio.channels not in (1, 2):
        raise ManifestError(f"[audio] channels must be 1 or 2, not {audio.channels}")

    layers = tuple(_parse_layers(raw.get("layer", [])))
    _assert_unique_names(layers)
    return Manifest(song=song, audio=audio, layers=layers, path=path)


def _parse_layers(entries: Iterable[dict]) -> Iterable[Layer]:
    """Yield validated Layer objects from the raw [[layer]] array."""
    for index, entry in enumerate(entries):
        try:
            layer = Layer(
                name=str(entry["name"]),
                engine=str(entry["engine"]).lower(),
                source=str(entry["source"]),
                cue=str(entry.get("cue", "1.1.1")),
                lead_in_seconds=float(entry.get("lead_in_seconds", 0.0)),
                gain_db=float(entry.get("gain_db", 0.0)),
                color=int(entry.get("color", 0)),
            )
        except KeyError as missing:
            raise ManifestError(f"[[layer]] #{index + 1} lacks required key {missing}") from None
        if layer.engine not in KNOWN_ENGINES:
            raise ManifestError(
                f"layer '{layer.name}': unknown engine '{layer.engine}'; "
                f"known: {sorted(KNOWN_ENGINES)}"
            )
        parse_cue(layer.cue)  # validates the notation; value discarded here
        yield layer


def _assert_unique_names(layers: tuple[Layer, ...]) -> None:
    """Track names are the idempotency key, so duplicates are a fault."""
    seen: set[str] = set()
    for layer in layers:
        if layer.name in seen:
            raise ManifestError(f"duplicate layer name '{layer.name}'")
        seen.add(layer.name)


# ---------------------------------------------------------------------------
# Musical time
# ---------------------------------------------------------------------------


def parse_cue(cue: str) -> tuple[int, int, int]:
    """
    Parse Live's ``bar.beat.tick`` notation into a one-based triple.

    Live displays and accepts positions as ``bars.beats.sixteenths``; the
    third field here is likewise a sixteenth-note index (1–4 in 4/4), not a
    MIDI tick, because that is what the user will read off Live's ruler.
    """
    parts = cue.split(".")
    if len(parts) != 3 or not all(part.isdigit() for part in parts):
        raise ManifestError(f"cue '{cue}' is not bar.beat.sixteenth (e.g. 17.1.1)")
    bar, beat, sixteenth = (int(part) for part in parts)
    if bar < 1 or beat < 1 or sixteenth < 1:
        raise ManifestError(f"cue '{cue}' fields are one-based; none may be 0")
    return bar, beat, sixteenth


def cue_to_beats(cue: str, song: Song) -> float:
    """
    Convert a cue to Live's internal unit: beats (quarter notes) from set start.

    Live's XML stores arrangement time in beats regardless of metre, with the
    quarter note as the unit; a 4/4 bar is therefore 4.0.  In a metre whose
    denominator is not 4, a "beat" as displayed is not a quarter note, so the
    conversion scales by 4 / denominator.
    """
    bar, beat, sixteenth = parse_cue(cue)
    numerator, denominator = song.time_sig
    beat_unit = 4.0 / denominator  # quarter notes per displayed beat
    return (
        (bar - 1) * numerator * beat_unit
        + (beat - 1) * beat_unit
        + (sixteenth - 1) * 0.25
    )


def seconds_to_beats(seconds: float, song: Song) -> float:
    """Seconds → quarter-note beats at the song's constant tempo."""
    # A constant tempo is assumed; a tempo-automated set would require the
    # tempo map from the .als, which the injector can read but this draft
    # does not integrate.  Recorded as a known limitation in the README.
    return seconds * song.tempo_bpm / 60.0
