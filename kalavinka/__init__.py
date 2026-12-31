"""
Kalavinka — GH-KALAVINKA-001 — the vocal-synthesis transport layer.

PURPOSE
    To convey rendered vocal stems, whatever engine begat them, into an
    Ableton Live Set, each upon its own track, at its proper position in
    the arrangement, without manual importation.  The engines in view are
    UTAU and OpenUtau (concatenative and DiffSinger), Synthesizer V Studio
    (1 and 2), Vocaloid 6, and the speech synthesisers VOICEPEAK and TALQu;
    but the layer is indifferent to provenance so long as a WAV emerges.

DESIGN
    The apparatus is a pipeline of three stages, each a module:

        engines.py    — COLLECT.  Each engine writes to its own habitual
                        place and with its own temporal convention (some
                        render from bar one, speech engines from nowhere in
                        particular).  A collector locates the file and
                        declares the engine's implicit start time.
        normalize.py  — CONFORM.  Every stem is resampled to the project
                        rate, bit-depth and channel count, then padded or
                        trimmed so that sample zero of the stem coincides
                        with the arrangement position the manifest names.
        als.py        — INJECT.  A Live Set (.als) is a gzip-compressed XML
                        document.  Rather than fabricate an AudioTrack from
                        nothing — the schema is undocumented and voluminous —
                        the injector clones a *template track* the user has
                        prepared inside the set, re-identifies it, and points
                        its clip at the conformed stem.

    manifest.py binds the three: a TOML document per song naming the tempo,
    the sample-rate contract, and each layer's engine, source, and cue.

SOURCES
    Ableton Live Set file format: observed structure of gzip-wrapped XML
        produced by Live 11/12 (undocumented by Ableton; conventions are
        inferred and verified empirically — see README §Verification).
    UTAU rendering: resampler/wavtool contract, as described in the UTAU
        user manual and the OpenUtau wiki (https://github.com/stakira/OpenUtau/wiki).
    Synthesizer V export behaviour: Dreamtonics Synthesizer V Studio manual,
        "Export" (renders from project start, per-track export available).
    VOICEPEAK command-line interface: AHS/Dreamtonics VOICEPEAK manual,
        "Command line usage" (-s text, -n narrator, -o out, -e emotions).
    ffmpeg aresample/soxr: https://ffmpeg.org/ffmpeg-filters.html#aresample

CAVEAT
    This draft was authored without an Ableton installation to hand.  The
    XML mechanics (cloning, identifier remapping, gzip round-trip) are unit
    tested against a synthetic set; the fidelity of those mechanics to a
    real Live 12 set is the first thing to verify, per README §Verification.
"""

__version__ = "0.2.0"
__all__ = ["manifest", "engines", "normalize", "als", "cli"]
