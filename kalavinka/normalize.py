"""
normalize.py — conform a collected Stem to the Live Set's audio contract.

PURPOSE
    Engines disagree on sample rate (44.1 vs 48 kHz), width (16-bit UTAU,
    float SynthV), channel count (mono UTAU, stereo Vocaloid), level, and
    where in the file the arrangement's sample zero falls.  This stage makes
    every stem identical in all those respects, so that the injector may
    place the file at the cue and be right.

DESIGN
    ffmpeg does the work — it is on every music workstation, it resamples
    with the soxr library at a quality no hand-rolled polyphase would match
    in a first draft, and its filter graph expresses pad/trim/gain in one
    pass.  The graph is:

        [atrim | adelay]  →  volume  →  aresample(soxr)  →  aformat/channels

    trim or delay first (at the source rate, where the numbers are exact),
    gain second (before resampling, so any clipping is visible in the
    source domain), resampling last.

    Output filenames carry a short content hash of the *source* file plus
    the contract, so a re-render of the same layer produces a new file and
    Live's sample cache is never fooled by an overwritten path.  Old
    versions are left in place; the injector always points at the newest.

    The stems tree:

        <stems_root>/<song slug>/<layer slug>/<layer slug>-<hash>.wav

SOURCES
    ffmpeg filters: atrim, adelay, volume, aresample, aformat —
        https://ffmpeg.org/ffmpeg-filters.html
    soxr resampler: https://sourceforge.net/p/soxr/wiki/Home/
"""

from __future__ import annotations

import hashlib
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .engines import Stem
from .manifest import AudioContract, Song


class ConformError(RuntimeError):
    """Raised when ffmpeg fails; the message carries ffmpeg's stderr tail."""


@dataclass(frozen=True)
class Conformed:
    """
    A stem after conformance, ready for injection.

    ``duration_seconds`` is re-measured from the output because pad/trim
    changed it; the injector needs the true length to set the clip end.
    """

    stem: Stem
    path: Path
    duration_seconds: float


def slugify(text: str) -> str:
    """
    Reduce a name to a filesystem-safe slug: lowercase ASCII, hyphens.

    Non-ASCII (e.g. テト) is dropped rather than transliterated; the layer
    name survives intact inside Live, this only names the file.
    """
    ascii_only = text.encode("ascii", "ignore").decode()
    slug = re.sub(r"[^A-Za-z0-9]+", "-", ascii_only).strip("-").lower()
    return slug or "layer"


def content_hash(path: Path, contract: AudioContract, implicit_start: float, gain_db: float) -> str:
    """
    Twelve hex characters identifying (source bytes, contract, timing, gain).

    Hashing the whole source is deliberate: engines overwrite the same
    output path on every render, so mtime alone would not distinguish a
    real change from a touch.  Stems are a few tens of MB; the cost is
    negligible against a render.
    """
    digest = hashlib.blake2b(digest_size=6)
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    digest.update(
        f"{contract.sample_rate}/{contract.bit_depth}/{contract.channels}/"
        f"{implicit_start:.6f}/{gain_db:.3f}".encode()
    )
    return digest.hexdigest()


def build_filter_graph(stem: Stem, contract: AudioContract) -> str:
    """
    Compose the ffmpeg -af string for this stem.

    Order matters and is explained in the module docstring.  ``adelay`` takes
    milliseconds per channel and needs one value per channel or ``all=1``;
    ``atrim`` takes seconds.
    """
    filters: list[str] = []

    if stem.implicit_start > 0:
        # The file has audio *before* the intended sample zero: cut it away.
        filters.append(f"atrim=start={stem.implicit_start:.6f}")
        filters.append("asetpts=PTS-STARTPTS")  # rebase timestamps after trim
    elif stem.implicit_start < 0:
        # The file starts *after* the intended sample zero: prepend silence.
        delay_ms = int(round(-stem.implicit_start * 1000))
        filters.append(f"adelay=delays={delay_ms}:all=1")

    if abs(stem.layer.gain_db) > 1e-6:
        filters.append(f"volume={stem.layer.gain_db:.3f}dB")

    # soxr with 28-bit precision is the "very high quality" preset.
    filters.append(
        f"aresample=resampler=soxr:precision=28:osr={contract.sample_rate}"
    )
    layout = "mono" if contract.channels == 1 else "stereo"
    filters.append(f"aformat=channel_layouts={layout}")
    return ",".join(filters)


def conform(stem: Stem, song: Song, contract: AudioContract, stems_root: Path) -> Conformed:
    """
    Run ffmpeg to produce the conformed stem; return its path and length.

    Idempotent: if the hashed output already exists it is returned as-is,
    so ``sync`` may be run freely.
    """
    layer_slug = slugify(stem.layer.name)
    out_dir = stems_root / slugify(song.title) / layer_slug
    out_dir.mkdir(parents=True, exist_ok=True)
    digest = content_hash(stem.path, contract, stem.implicit_start, stem.layer.gain_db)
    out_path = out_dir / f"{layer_slug}-{digest}.wav"

    if not out_path.exists():
        command = [
            "ffmpeg", "-v", "error", "-y",
            "-i", str(stem.path),
            "-af", build_filter_graph(stem, contract),
            "-c:a", contract.ffmpeg_codec,
            "-ar", str(contract.sample_rate),
            "-ac", str(contract.channels),
            # RIFF/WAVE with a plain (non-extensible) header where possible,
            # which Live reads without complaint.
            "-rf64", "never",
            str(out_path),
        ]
        try:
            subprocess.run(command, capture_output=True, text=True, check=True)
        except subprocess.CalledProcessError as error:
            tail = error.stderr.strip().splitlines()[-5:]
            raise ConformError(
                f"ffmpeg failed for layer '{stem.layer.name}':\n" + "\n".join(tail)
            ) from error
        except OSError as error:
            raise ConformError(f"ffmpeg not found on PATH: {error}") from error

    from .engines import probe_wav  # local import avoids a cycle at module load

    _rate, _channels, _width, duration = probe_wav(out_path)
    return Conformed(stem=stem, path=out_path, duration_seconds=duration)
