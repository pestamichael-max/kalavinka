"""
als.py — injection of conformed stems into an Ableton Live Set.

PURPOSE
    To place each conformed stem on its own track in the arrangement of an
    existing Live Set, at the beat the manifest's cue names, so that Live,
    on opening the set, presents the layers already imported.

DESIGN
    A ``.als`` is XML compressed with gzip.  Its schema is unpublished and a
    bare AudioTrack element runs to hundreds of lines of routing, mixer and
    automation state, most of it opaque.  This injector therefore never
    composes a track: it requires that the set contain one *template*
    audio track (by default named ``KALAVINKA``) holding exactly one audio
    clip, and it clones that track and clip for every layer, altering only
    what must differ — name, colour, identifiers, clip position and length,
    and the sample reference.  Whatever routing, sends and devices the user
    put on the template are inherited by every layer, which is a feature:
    a send to the vocal reverb bus configured once is configured for all.

    Identifier discipline.  Live sets carry three kinds of numeric identity:
        (a) track ``Id`` attributes, unique across tracks;
        (b) local ids on clips, warp markers and the like, unique within
            their container;
        (c) *pointee* ids on automatable targets (``AutomationTarget``,
            ``ModulationTarget`` …), unique across the whole set and
            allocated from ``LiveSet/NextPointeeId``.
    A cloned track keeps (b) untouched, receives a fresh (a), and has every
    (c) reassigned from ``NextPointeeId`` — with any ``PointeeId`` reference
    inside the clone rewritten through the same map — after which
    ``NextPointeeId`` is advanced.  This is the part of the design most
    likely to need adjustment against a real set; see README §Verification.

    Idempotency.  If a track bearing the layer's name already exists, its
    arrangement clips are replaced rather than a second track added; a set
    may thus be re-synchronised after every render.

    Tempo.  The set's manual tempo is read (``MasterTrack`` in Live 11,
    ``MainTrack`` in Live 12) and compared with the manifest; disagreement
    is reported, and the manifest wins for beat arithmetic, because the
    manifest is what the person edited last.

SOURCES
    Ableton Live Set structure: empirical, from sets saved by Live 11 and 12.
        Element paths cited inline where used.
    gzip: https://docs.python.org/3/library/gzip.html
    xml.etree.ElementTree: https://docs.python.org/3/library/xml.etree.elementtree.html
        (attribute order is preserved on write since Python 3.8, which
        keeps diffs against Live's own output legible).

KNOWN UNKNOWNS (each verified or corrected in the first live test)
    * The exact set of element tags whose ``Id`` is a pointee.  Rule used:
      tag ends with ``Target``.
    * ``FileRef/RelativePathType`` semantics; the template's value is kept
      and only ``RelativePath``/``Path`` are rewritten.
    * Whether Live tolerates a stale ``OriginalCrc``; it is zeroed here on
      the hypothesis that zero means "unknown, do not compare".
    * Path separator Live expects in ``FileRef/Path`` on Windows (forward
      slashes are written, as Live 11+ appears to do).
"""

from __future__ import annotations

import copy
import gzip
import shutil
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

from .manifest import Layer, Manifest, cue_to_beats, seconds_to_beats
from .normalize import Conformed

DEFAULT_TEMPLATE_NAME = "KALAVINKA"

# Track element tags that occupy the Tracks list ahead of the returns.
TRACK_TAGS = ("AudioTrack", "MidiTrack", "GroupTrack")


class InjectError(RuntimeError):
    """Raised when the set lacks what injection requires; message says what."""


# ---------------------------------------------------------------------------
# Reading and writing the set
# ---------------------------------------------------------------------------


def read_set(path: Path) -> ET.ElementTree:
    """
    Parse a .als (gzip) or a bare .xml (as produced by ``gunzip`` for study).

    The magic bytes decide, not the extension, because inspecting a set is
    commonly done on a decompressed copy.
    """
    raw = path.read_bytes()
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    return ET.ElementTree(ET.fromstring(raw))


def write_set(tree: ET.ElementTree, path: Path, backup: bool = True) -> Path | None:
    """
    Serialise the tree to gzip XML at ``path``; optionally back up first.

    The backup sits beside the set as ``<name>.kalavinka-<epoch>.als`` so
    that Live's own ``Backup/`` folder is not disturbed and the user can
    see at a glance which copies this tool made.
    """
    backup_path: Path | None = None
    if backup and path.exists():
        backup_path = path.with_name(f"{path.stem}.kalavinka-{int(time.time())}{path.suffix}")
        shutil.copy2(path, backup_path)
    # Live writes tab-indented XML with an explicit declaration; ET can be
    # asked for both, and gzip level 9 approximates Live's own file sizes.
    ET.indent(tree, space="\t")
    payload = ET.tostring(tree.getroot(), encoding="UTF-8", xml_declaration=True)
    path.write_bytes(gzip.compress(payload, compresslevel=9))
    return backup_path


# ---------------------------------------------------------------------------
# Navigation helpers
# ---------------------------------------------------------------------------


def _live_set(tree: ET.ElementTree) -> ET.Element:
    """The ``<LiveSet>`` element; every set has exactly one."""
    live_set = tree.getroot().find("LiveSet")
    if live_set is None:
        raise InjectError("no <LiveSet> element: is this an Ableton Live Set?")
    return live_set


def _tracks(tree: ET.ElementTree) -> ET.Element:
    tracks = _live_set(tree).find("Tracks")
    if tracks is None:
        raise InjectError("no <Tracks> element in LiveSet")
    return tracks


def track_name(track: ET.Element) -> str:
    """
    The name Live displays: ``UserName`` if set, else ``EffectiveName``.

    Path: ``<Track>/Name/UserName@Value`` and ``.../Name/EffectiveName@Value``.
    """
    name = track.find("Name")
    if name is None:
        return ""
    user = name.find("UserName")
    if user is not None and user.get("Value"):
        return user.get("Value", "")
    effective = name.find("EffectiveName")
    return effective.get("Value", "") if effective is not None else ""


def find_track(tree: ET.ElementTree, name: str) -> ET.Element | None:
    """First audio track whose displayed name equals ``name``."""
    for track in _tracks(tree).findall("AudioTrack"):
        if track_name(track) == name:
            return track
    return None


def read_tempo(tree: ET.ElementTree) -> float | None:
    """
    The set's manual tempo, or None if the element is not where expected.

    Live 11: ``LiveSet/MasterTrack/DeviceChain/Mixer/Tempo/Manual@Value``;
    Live 12 renamed the master track element ``MainTrack``.
    """
    live_set = _live_set(tree)
    for master_tag in ("MainTrack", "MasterTrack"):
        manual = live_set.find(f"{master_tag}/DeviceChain/Mixer/Tempo/Manual")
        if manual is not None and manual.get("Value"):
            return float(manual.get("Value", "0"))
    return None


def _events_container(track: ET.Element) -> ET.Element:
    """
    The arrangement clip list of an audio track.

    Path: ``AudioTrack/DeviceChain/MainSequencer/Sample/ArrangerAutomation/Events``.
    """
    events = track.find("DeviceChain/MainSequencer/Sample/ArrangerAutomation/Events")
    if events is None:
        raise InjectError(
            f"track '{track_name(track)}' has no arrangement Events container; "
            "is it an audio track?"
        )
    return events


# ---------------------------------------------------------------------------
# Identifier remapping
# ---------------------------------------------------------------------------


def _is_pointee(element: ET.Element) -> bool:
    """Heuristic: automatable targets carry set-global pointee ids."""
    return element.tag.endswith("Target")


def _next_pointee(tree: ET.ElementTree) -> ET.Element:
    element = _live_set(tree).find("NextPointeeId")
    if element is None:
        raise InjectError("LiveSet lacks <NextPointeeId>; cannot allocate ids safely")
    return element


def remap_pointees(tree: ET.ElementTree, subtree: ET.Element) -> dict[int, int]:
    """
    Give every pointee in ``subtree`` a fresh id and rewrite references.

    Returns the old→new map (useful in tests).  ``NextPointeeId`` is
    advanced past the last id issued.
    """
    counter_element = _next_pointee(tree)
    next_id = int(counter_element.get("Value", "0"))
    mapping: dict[int, int] = {}

    for element in subtree.iter():
        if "Id" in element.attrib and _is_pointee(element):
            old = int(element.get("Id", "0"))
            mapping[old] = next_id
            element.set("Id", str(next_id))
            next_id += 1

    # References: <PointeeId Value="N"/> inside automation envelopes etc.
    for reference in subtree.iter("PointeeId"):
        old = int(reference.get("Value", "-1"))
        if old in mapping:
            reference.set("Value", str(mapping[old]))

    counter_element.set("Value", str(next_id))
    return mapping


def _fresh_track_id(tree: ET.ElementTree) -> int:
    """One more than the largest track Id in the set, returns included."""
    ids = [int(track.get("Id", "0")) for track in _tracks(tree)]
    return (max(ids) + 1) if ids else 0


# ---------------------------------------------------------------------------
# Clip fabrication
# ---------------------------------------------------------------------------


def _set_value(parent: ET.Element, tag: str, value: str) -> None:
    """Set ``<tag Value="…"/>`` beneath ``parent``, creating it if absent."""
    child = parent.find(tag)
    if child is None:
        child = ET.SubElement(parent, tag)
    child.set("Value", value)


def _fmt(number: float) -> str:
    """Format a beat value as Live does: integral values without a point."""
    return str(int(number)) if float(number).is_integer() else repr(float(number))


def fabricate_clip(
    prototype: ET.Element,
    conformed: Conformed,
    manifest: Manifest,
    set_dir: Path,
    clip_id: int,
) -> ET.Element:
    """
    Clone ``prototype`` (the template's clip) and rewrite it for this stem.

    Everything not listed here — envelopes, follow actions, fades — is
    inherited from the template clip, which is the intended behaviour.
    """
    layer: Layer = conformed.stem.layer
    start_beats = cue_to_beats(layer.cue, manifest.song)
    length_beats = seconds_to_beats(conformed.duration_seconds, manifest.song)
    end_beats = start_beats + length_beats

    clip = copy.deepcopy(prototype)
    clip.set("Id", str(clip_id))
    clip.set("Time", _fmt(start_beats))  # arrangement position, in beats

    _set_value(clip, "CurrentStart", _fmt(start_beats))
    _set_value(clip, "CurrentEnd", _fmt(end_beats))
    _set_value(clip, "Name", layer.name)
    _set_value(clip, "Color", str(layer.color))
    # Unwarped: the stem was rendered at the project tempo and must play at
    # its native rate; warping would invite Live to "correct" it.
    _set_value(clip, "IsWarped", "false")

    loop = clip.find("Loop")
    if loop is None:
        loop = ET.SubElement(clip, "Loop")
    # Loop positions are clip-relative (0 = clip start), unlike CurrentStart.
    _set_value(loop, "LoopStart", "0")
    _set_value(loop, "LoopEnd", _fmt(length_beats))
    _set_value(loop, "StartRelative", "0")
    _set_value(loop, "LoopOn", "false")
    _set_value(loop, "OutMarker", _fmt(length_beats))
    _set_value(loop, "HiddenLoopStart", "0")
    _set_value(loop, "HiddenLoopEnd", _fmt(length_beats))

    _rewrite_sample_ref(clip, conformed, manifest, set_dir)
    _rewrite_warp_markers(clip, conformed.duration_seconds, length_beats)
    return clip


def _rewrite_sample_ref(
    clip: ET.Element, conformed: Conformed, manifest: Manifest, set_dir: Path
) -> None:
    """
    Point ``SampleRef/FileRef`` at the conformed stem.

    Live keeps both an absolute ``Path`` and a ``RelativePath`` (relative to
    the project folder when ``RelativePathType`` says so).  Both are written;
    Live tries the relative first and falls back to the absolute, and either
    resolving is enough to avoid the "missing sample" dialogue.
    """
    sample_ref = clip.find("SampleRef")
    if sample_ref is None:
        raise InjectError("template clip has no <SampleRef>; is it an audio clip?")
    file_ref = sample_ref.find("FileRef")
    if file_ref is None:
        raise InjectError("template clip has no <FileRef>")

    absolute = conformed.path.resolve()
    try:
        relative = absolute.relative_to(set_dir.resolve()).as_posix()
    except ValueError:
        # Stem lives outside the project folder: relative path is meaningless,
        # leave it empty and rely on the absolute.
        relative = ""

    _set_value(file_ref, "Path", absolute.as_posix())
    _set_value(file_ref, "RelativePath", relative)
    _set_value(file_ref, "OriginalFileSize", str(absolute.stat().st_size))
    _set_value(file_ref, "OriginalCrc", "0")  # see KNOWN UNKNOWNS

    _set_value(sample_ref, "LastModDate", str(int(absolute.stat().st_mtime)))
    frames = int(round(conformed.duration_seconds * manifest.audio.sample_rate))
    _set_value(sample_ref, "DefaultDuration", str(frames))
    _set_value(sample_ref, "DefaultSampleRate", str(manifest.audio.sample_rate))


def _rewrite_warp_markers(clip: ET.Element, seconds: float, beats: float) -> None:
    """
    Replace the template's warp markers with two spanning the whole stem.

    Even an unwarped clip carries markers; a stale pair from the template
    (which described a different file) could confuse Live's display.  Two
    markers mapping 0→0 and duration→beats describe an unwarped clip exactly.
    """
    markers = clip.find("WarpMarkers")
    if markers is None:
        return
    for child in list(markers):
        markers.remove(child)
    ET.SubElement(markers, "WarpMarker", Id="0", SecTime="0", BeatTime="0")
    ET.SubElement(
        markers, "WarpMarker", Id="1", SecTime=repr(float(seconds)), BeatTime=_fmt(beats)
    )


# ---------------------------------------------------------------------------
# Track injection
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class InjectionReport:
    """What happened to one layer: created or replaced, and where."""

    layer: str
    action: str  # "created" | "replaced"
    track_id: int
    start_beats: float
    length_beats: float


def _insert_before_returns(tracks: ET.Element, track: ET.Element) -> None:
    """Append after the last ordinary track, before any ReturnTrack."""
    children = list(tracks)
    insert_at = len(children)
    for index, child in enumerate(children):
        if child.tag == "ReturnTrack":
            insert_at = index
            break
    tracks.insert(insert_at, track)


def inject_layer(
    tree: ET.ElementTree,
    template: ET.Element,
    conformed: Conformed,
    manifest: Manifest,
    set_dir: Path,
) -> InjectionReport:
    """
    Ensure a track for the layer exists and holds exactly this stem's clip.

    Existing track of the same name → its arrangement clips are replaced.
    Otherwise the template is cloned, re-identified, renamed and coloured.
    """
    layer = conformed.stem.layer
    prototype_events = _events_container(template)
    prototypes = prototype_events.findall("AudioClip")
    if len(prototypes) != 1:
        raise InjectError(
            f"template track '{track_name(template)}' must hold exactly one "
            f"arrangement audio clip; found {len(prototypes)}"
        )
    prototype = prototypes[0]

    existing = find_track(tree, layer.name)
    if existing is not None and existing is not template:
        track = existing
        action = "replaced"
    else:
        track = copy.deepcopy(template)
        track.set("Id", str(_fresh_track_id(tree)))
        name = track.find("Name")
        if name is None:
            name = ET.SubElement(track, "Name")
        _set_value(name, "EffectiveName", layer.name)
        _set_value(name, "UserName", layer.name)
        _set_value(track, "Color", str(layer.color))
        remap_pointees(tree, track)
        _insert_before_returns(_tracks(tree), track)
        action = "created"

    events = _events_container(track)
    for child in list(events):
        events.remove(child)
    clip = fabricate_clip(prototype, conformed, manifest, set_dir, clip_id=0)
    events.append(clip)

    return InjectionReport(
        layer=layer.name,
        action=action,
        track_id=int(track.get("Id", "-1")),
        start_beats=float(clip.get("Time", "0")),
        length_beats=float(clip.find("Loop/LoopEnd").get("Value", "0")),  # type: ignore[union-attr]
    )


def inject(
    set_path: Path,
    manifest: Manifest,
    conformed_layers: list[Conformed],
    template_name: str = DEFAULT_TEMPLATE_NAME,
    backup: bool = True,
) -> tuple[list[InjectionReport], Path | None, float | None]:
    """
    Inject every conformed layer into the set at ``set_path`` and save.

    Returns (reports, backup path, tempo found in the set or None).  The
    tempo is returned rather than acted upon so that the CLI can warn
    when set and manifest disagree.
    """
    tree = read_set(set_path)
    template = find_track(tree, template_name)
    if template is None:
        raise InjectError(
            f"no audio track named '{template_name}' in {set_path.name}; "
            "create one, place any audio clip on it in Arrangement, and save"
        )
    set_tempo = read_tempo(tree)
    reports = [
        inject_layer(tree, template, conformed, manifest, set_path.parent)
        for conformed in conformed_layers
    ]
    backup_path = write_set(tree, set_path, backup=backup)
    return reports, backup_path, set_tempo
