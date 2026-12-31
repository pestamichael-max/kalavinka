# Kalavinka: design

GH-KALAVINKA-001, version 0.2.0. Written on 30 December 2026 from the code and its
module notes, after the program was built. It describes what exists, not an earlier
plan. Drafted by Claude; no independent human review is recorded.

## Purpose

Put finished vocal recordings from any singing or speech program into an Ableton
Live set, one track for each layer, at the right bar, without importing by hand.

## Stages

| Stage | Module | Does |
|---|---|---|
| Describe | `manifest.py` | Reads one TOML file per song: tempo, format, layers, cues |
| Collect | `engines.py` | Finds each layer's newest render and knows when it starts |
| Conform | `normalize.py` | Gives every file the same rate, depth, channels and start |
| Inject | `als.py` | Clones the template track and places the clip |

`cli.py` offers `collect`, `conform`, `inject` (also called `sync`) and `inspect`.

## Decisions

| Decision | Reason |
|---|---|
| Work with rendered files, not plugins | Several of the singing programs have no plugin form |
| Edit the set file while Live is closed | Live offers no way to script this from outside |
| Clone a template track, never build one | The file format is unpublished, and the user's routing is kept |
| Copy the set aside before writing | A bad edit must be recoverable |
| Name conformed files by their content | Live's cache is not fooled by an overwritten file |
| A second run replaces clips in place | Tracks are never duplicated |
| Tuning is not described here | It belongs to the singing program's own project |
| Only Python's standard library, plus ffmpeg | Little to install or keep up to date |

## Limits

- **Never tested with Ableton Live itself.** The file layout is an assumption until
  the README's verification steps are done. Work on a copy of a set.
- Constant tempo only, and the Arrangement view only.
- It does not read clips back out of Live.

## Testing

Thirteen tests cover the manifest, cue arithmetic, finding the newest file,
conforming audio, and the whole injection into an invented set file.
