"""
cli.py — the operator's interface to the transport layer.

PURPOSE
    Three verbs, mirroring the three stages, and a fourth that runs them in
    sequence:

        kalavinka collect  MANIFEST            locate and measure every layer
        kalavinka conform  MANIFEST            collect, then conform into the stems tree
        kalavinka inject   MANIFEST SET.als    collect, conform, and write the set
        kalavinka sync     MANIFEST SET.als    alias of inject (the habitual call)

DESIGN
    argparse only.  Every verb prints a one-line-per-layer ledger so the
    operator can read at a glance which file was taken and where it landed;
    ``--json`` emits the same as machine-readable output for a Max for Live
    device or a shell pipeline to consume.

    Exit codes: 0 success; 2 manifest fault; 3 collection fault; 4 conformance
    fault; 5 injection fault.  Distinct codes so a batch script can tell a
    missing render from a broken set.

SOURCES
    argparse: https://docs.python.org/3/library/argparse.html
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import als, engines, manifest as manifest_mod, normalize
from .als import DEFAULT_TEMPLATE_NAME


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kalavinka",
        description="Transport rendered vocal stems into an Ableton Live Set, one track per layer.",
    )
    parser.add_argument("--json", action="store_true", help="emit machine-readable output")
    verbs = parser.add_subparsers(dest="verb", required=True)

    collect = verbs.add_parser("collect", help="locate and measure every layer's render")
    collect.add_argument("manifest", type=Path)

    conform = verbs.add_parser("conform", help="collect, then conform stems to the audio contract")
    conform.add_argument("manifest", type=Path)
    conform.add_argument("--stems", type=Path, default=None,
                         help="stems root (default: <manifest dir>/Stems)")

    inspect = verbs.add_parser(
        "inspect",
        help="dump a set's template track (or the whole set) as XML, for schema verification",
    )
    inspect.add_argument("set", type=Path)
    inspect.add_argument("--template", default=DEFAULT_TEMPLATE_NAME)
    inspect.add_argument("--all", action="store_true", help="dump the entire set, not just the template")
    inspect.add_argument("-o", "--out", type=Path, default=None, help="write to file instead of stdout")

    for verb in ("inject", "sync"):
        inject = verbs.add_parser(verb, help="collect, conform, and write layers into the set")
        inject.add_argument("manifest", type=Path)
        inject.add_argument("set", type=Path, help="the .als to write into")
        inject.add_argument("--stems", type=Path, default=None,
                            help="stems root (default: <set dir>/Samples/Kalavinka)")
        inject.add_argument("--template", default=DEFAULT_TEMPLATE_NAME,
                            help=f"template track name (default: {DEFAULT_TEMPLATE_NAME})")
        inject.add_argument("--no-backup", action="store_true",
                            help="do not copy the set aside before writing")
    return parser


def _do_collect(mf: manifest_mod.Manifest) -> list[engines.Stem]:
    base = mf.path.parent if mf.path else None
    return [engines.collect(layer, base) for layer in mf.layers]


def _do_conform(mf: manifest_mod.Manifest, stems: list[engines.Stem], root: Path) -> list[normalize.Conformed]:
    return [normalize.conform(stem, mf.song, mf.audio, root) for stem in stems]


def main(argv: list[str] | None = None) -> int:
    """Entry point; returns the process exit code."""
    args = _parser().parse_args(argv)

    if args.verb == "inspect":
        return _do_inspect(args)

    try:
        mf = manifest_mod.load(args.manifest)
    except (manifest_mod.ManifestError, OSError) as error:
        print(f"manifest: {error}", file=sys.stderr)
        return 2

    try:
        stems = _do_collect(mf)
    except engines.CollectError as error:
        print(f"collect: {error}", file=sys.stderr)
        return 3

    if args.verb == "collect":
        _emit(args.json, [
            {"layer": s.layer.name, "engine": s.layer.engine, "file": str(s.path),
             "sr": s.sample_rate, "ch": s.channels, "bits": s.bit_depth,
             "seconds": round(s.duration_seconds, 3), "implicit_start": s.implicit_start}
            for s in stems
        ])
        return 0

    if args.verb == "conform":
        root = args.stems or (args.manifest.parent / "Stems")
    else:
        root = args.stems or (args.set.parent / "Samples" / "Kalavinka")

    try:
        conformed = _do_conform(mf, stems, root)
    except normalize.ConformError as error:
        print(f"conform: {error}", file=sys.stderr)
        return 4

    if args.verb == "conform":
        _emit(args.json, [
            {"layer": c.stem.layer.name, "file": str(c.path), "seconds": round(c.duration_seconds, 3)}
            for c in conformed
        ])
        return 0

    try:
        reports, backup, set_tempo = als.inject(
            args.set, mf, conformed, template_name=args.template, backup=not args.no_backup
        )
    except (als.InjectError, OSError) as error:
        print(f"inject: {error}", file=sys.stderr)
        return 5

    if set_tempo is not None and abs(set_tempo - mf.song.tempo_bpm) > 1e-3:
        # Not fatal: the manifest governs beat arithmetic, but the operator
        # must know the two disagree or clips will land in the wrong bars.
        print(
            f"warning: set tempo {set_tempo:g} BPM ≠ manifest {mf.song.tempo_bpm:g} BPM; "
            "manifest used for placement",
            file=sys.stderr,
        )
    _emit(args.json, [
        {"layer": r.layer, "action": r.action, "track_id": r.track_id,
         "start_beats": r.start_beats, "length_beats": round(r.length_beats, 4)}
        for r in reports
    ] + ([{"backup": str(backup)}] if backup else []))
    return 0


def _do_inspect(args: argparse.Namespace) -> int:
    """
    Print the template track's XML (or the whole set) in readable form.

    This is the verification instrument: the operator saves a set with a
    KALAVINKA track in Live, runs ``inspect``, and compares the real element
    paths against those the injector assumes (README §Verification).
    """
    import xml.etree.ElementTree as ET

    try:
        tree = als.read_set(args.set)
    except (OSError, ET.ParseError) as error:
        print(f"inspect: {error}", file=sys.stderr)
        return 5
    if args.all:
        node = tree.getroot()
    else:
        node = als.find_track(tree, args.template)
        if node is None:
            print(f"inspect: no audio track named '{args.template}'", file=sys.stderr)
            return 5
    ET.indent(node, space="  ")
    text = ET.tostring(node, encoding="unicode")
    if args.out:
        args.out.write_text(text, encoding="utf-8")
        print(f"wrote {args.out} ({len(text):,} chars)")
    else:
        try:
            print(text)
        except BrokenPipeError:  # downstream `head` closed the pipe; not a fault
            pass
    return 0


def _emit(as_json: bool, rows: list[dict]) -> None:
    """Print rows either as JSON or as an aligned human ledger."""
    if as_json:
        print(json.dumps(rows, indent=2))
        return
    for row in rows:
        print("  ".join(f"{key}={value}" for key, value in row.items()))


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
