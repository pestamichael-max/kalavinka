# Kalavinka — GH-KALAVINKA-001

*The vocal-synthesis transport layer: rendered stems from any engine, into Ableton Live, one track per layer, at the right bar.*

> **Alpha.** Not yet tested with Ableton Live itself. Work on a copy of your set, and
> follow the verification steps below first.

## The problem it solves

Live has no ARA and no headless scripting; UTAU, OpenUtau and VOICEPEAK have no plugin form at all. The honest architecture is therefore **stems, not plugins**: every engine renders to disk, and something carries those files into the set — on their own tracks, at their cue, inheriting the routing you want for vocals. Kalavinka is that something. It edits the `.als` directly (gzip-wrapped XML) with Live closed.

## Requirements

* Windows music workstation (or anything with Python ≥ 3.11 and `ffmpeg` on PATH)
* No third-party Python packages. `tomllib`, `wave`, `gzip`, `xml.etree` are all standard library.

## The template-track convention

Kalavinka never composes a Live track from nothing — the schema is undocumented and hundreds of lines deep. Instead:

1. In your set, create an **audio track named `KALAVINKA`**.
2. Route it as you want every vocal layer routed: output to your vocal bus, send to the vocal reverb, whatever devices should sit on every layer.
3. Drop **any one audio clip** on it in Arrangement view (a one-bar noise clip is fine; it is only a prototype).
4. Save.

Every layer becomes a clone of that track: same routing, same devices, new name, new colour, fresh identifiers, and a clip pointing at the conformed stem. The template itself is never modified.

## Manifest

One TOML per song — see `examples/machine_love.toml`. It names tempo, the audio contract (48 kHz / 24-bit / stereo by default), and each layer's engine, source path or glob (newest match wins), cue in Live's `bar.beat.sixteenth` notation, and optional `lead_in_seconds` / `gain_db` / `color`.

Engine timing conventions the collectors assume — verify each on first use:

| engine | render begins at | notes |
|---|---|---|
| `utau` | first UST note | keep the leading rest, or set a negative `lead_in_seconds` |
| `openutau` | project start | |
| `synthv` | bar 1 | use "export per track" |
| `vocaloid` | project start | |
| `voicepeak`, `talqu` | first phoneme | placement is entirely the `cue` |
| `generic` | as the manifest says | |

## Usage

```
python -m kalavinka.cli collect  song.toml                # what would be taken, and its measurements
python -m kalavinka.cli conform  song.toml                # write conformed stems (no set touched)
python -m kalavinka.cli sync     song.toml "My Song.als"  # collect, conform, inject, save
python -m kalavinka.cli inspect  "My Song.als"            # dump the KALAVINKA track's XML
```

`sync` copies the set aside as `My Song.kalavinka-<epoch>.als` before writing. Re-running `sync` after a re-render replaces each layer's clip in place; it never duplicates tracks. Conformed stems land in `<set folder>/Samples/Kalavinka/<song>/<layer>/<layer>-<hash>.wav`, hash-named so Live's sample cache is never fooled by an overwrite.

`--json` on any verb yields machine-readable output for a shell pipeline or a Max for Live device.

## Verification — do this before trusting it on a real project

This draft was written without a Live installation. The XML mechanics are unit-tested against a synthetic set that reproduces the element paths the injector touches; whether those paths match Live 12 exactly is the open question. Close it thus:

1. New empty set. Add the `KALAVINKA` track per the convention above. Save as `probe.als`.
2. `python -m kalavinka.cli inspect probe.als -o probe-track.xml` — keep that file; it is the ground truth for the injector's assumptions, listed under **Known unknowns** in `kalavinka/als.py`.
3. Make a manifest with one `generic` layer pointing at any short WAV, `cue = "5.1.1"`. `sync` it into `probe.als`.
4. Open `probe.als` in Live. Pass criteria: the set opens without a dialogue; a track named after the layer exists after `KALAVINKA` and before the returns, coloured as specified, with the template's routing; the clip sits at bar 5, unwarped, at the stem's true length; no "missing sample" prompt; volume automation on the new track does not move the template's fader (the pointee-remap test).
5. Re-run `sync`; confirm no second track appears.

The four assumptions most likely to need a one-line correction: which element tags carry pointee ids; `RelativePathType` semantics; whether `OriginalCrc = 0` is tolerated; path-separator style in `FileRef/Path`.

## Tests

```
python -m unittest discover -s tests -v
```

Thirteen tests: manifest arithmetic (including 6/8), glob-newest collection, ffmpeg conformance with pad and trim, and the full injection path — cloning, id allocation, pointee remapping with reference rewriting, `NextPointeeId` advancement, clip placement, insertion before returns, idempotent replacement, gzip round-trip.

## Known limitations

* Constant tempo only. The injector reads the set's manual tempo and warns on disagreement; tempo automation is not consulted.
* Arrangement view only. Session-view clip slots (for the A/B rig) are the next increment: the `ClipSlotList` under `MainSequencer` is the target.
* No round-trip *out* of Live yet (the `.als` → manifest reader that extracts melody and clip positions). Same file format, opposite direction; planned as the second half of the layer.

## Sources

* Ableton Live Set structure: empirical, from Live 11/12 output (undocumented).
* UTAU resampler/wavtool contract: OpenUtau wiki, *Resamplers*; UTAU manual.
* Synthesizer V Studio manual, *Exporting audio*; Dreamtonics release notes on ARA (Pro Tools only).
* VOICEPEAK manual, *Command line usage*.
* ffmpeg filter documentation: `atrim`, `adelay`, `volume`, `aresample` (soxr), `aformat`.

## Licence

**The music you make with Kalavinka is yours, including music you sell.** You do not need a commercial licence for that.

Licensed under AGPL-3.0; see [LICENSE](LICENSE). Commercial licences are available from Griswold & Hamilton Technologies LLC.
