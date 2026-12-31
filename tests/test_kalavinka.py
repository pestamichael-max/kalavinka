"""
tests/test_kalavinka.py — exercises the transport layer end to end.

WHAT IS AND IS NOT PROVEN HERE
    Proven: manifest parsing and beat arithmetic; collection by glob with
    newest-wins; ffmpeg conformance (rate, width, channels, pad/trim); the
    XML mechanics of injection — template cloning, track id allocation,
    pointee remapping with reference rewriting, NextPointeeId advancement,
    clip placement, insertion before returns, idempotent replacement, and
    gzip round-trip.

    Not proven: that the synthetic set below matches Live's real schema in
    every particular.  It reproduces the element paths the injector touches,
    at the depth it touches them, and nothing more.  README §Verification
    describes the live test that closes the gap.

Run with:  python -m pytest tests/  (or  python -m unittest discover tests)
"""

from __future__ import annotations

import gzip
import struct
import tempfile
import unittest
import wave
import xml.etree.ElementTree as ET
from pathlib import Path

from kalavinka import als, engines, manifest as mf, normalize

# ---------------------------------------------------------------------------
# Synthetic Live Set: the paths the injector touches, and a decoy return.
# ---------------------------------------------------------------------------

SYNTHETIC_SET = """<?xml version="1.0" encoding="UTF-8"?>
<Ableton MajorVersion="5" MinorVersion="12.0_12049" Creator="Ableton Live 12.0" Revision="synthetic">
\t<LiveSet>
\t\t<NextPointeeId Value="30000" />
\t\t<Tracks>
\t\t\t<MidiTrack Id="10">
\t\t\t\t<Name><EffectiveName Value="1-MIDI" /><UserName Value="" /></Name>
\t\t\t</MidiTrack>
\t\t\t<AudioTrack Id="11">
\t\t\t\t<Name><EffectiveName Value="2-Audio" /><UserName Value="KALAVINKA" /></Name>
\t\t\t\t<Color Value="3" />
\t\t\t\t<AutomationEnvelopes><Envelopes>
\t\t\t\t\t<AutomationEnvelope Id="0"><EnvelopeTarget><PointeeId Value="20001" /></EnvelopeTarget></AutomationEnvelope>
\t\t\t\t</Envelopes></AutomationEnvelopes>
\t\t\t\t<DeviceChain>
\t\t\t\t\t<Mixer>
\t\t\t\t\t\t<Volume><AutomationTarget Id="20001" /><ModulationTarget Id="20002" /></Volume>
\t\t\t\t\t\t<Pan><AutomationTarget Id="20003" /></Pan>
\t\t\t\t\t</Mixer>
\t\t\t\t\t<MainSequencer>
\t\t\t\t\t\t<Sample><ArrangerAutomation><Events>
\t\t\t\t\t\t\t<AudioClip Id="0" Time="4">
\t\t\t\t\t\t\t\t<CurrentStart Value="4" /><CurrentEnd Value="8" />
\t\t\t\t\t\t\t\t<Loop><LoopStart Value="0" /><LoopEnd Value="4" /><StartRelative Value="0" /><LoopOn Value="false" /><OutMarker Value="4" /><HiddenLoopStart Value="0" /><HiddenLoopEnd Value="4" /></Loop>
\t\t\t\t\t\t\t\t<Name Value="template clip" /><Color Value="3" /><IsWarped Value="true" />
\t\t\t\t\t\t\t\t<SampleRef>
\t\t\t\t\t\t\t\t\t<FileRef><RelativePathType Value="3" /><RelativePath Value="Samples/x.wav" /><Path Value="C:/x.wav" /><OriginalFileSize Value="1" /><OriginalCrc Value="9" /></FileRef>
\t\t\t\t\t\t\t\t\t<LastModDate Value="1" /><DefaultDuration Value="1" /><DefaultSampleRate Value="44100" />
\t\t\t\t\t\t\t\t</SampleRef>
\t\t\t\t\t\t\t\t<WarpMarkers><WarpMarker Id="0" SecTime="0" BeatTime="0" /><WarpMarker Id="1" SecTime="1" BeatTime="2" /></WarpMarkers>
\t\t\t\t\t\t\t</AudioClip>
\t\t\t\t\t\t</Events></ArrangerAutomation></Sample>
\t\t\t\t\t</MainSequencer>
\t\t\t\t</DeviceChain>
\t\t\t</AudioTrack>
\t\t\t<ReturnTrack Id="12"><Name><EffectiveName Value="A-Reverb" /><UserName Value="" /></Name></ReturnTrack>
\t\t</Tracks>
\t\t<MainTrack><DeviceChain><Mixer><Tempo><Manual Value="176" /></Tempo></Mixer></DeviceChain></MainTrack>
\t</LiveSet>
</Ableton>
"""

MANIFEST = """
[song]
title = "Machine Love (test)"
tempo_bpm = 176.0
time_sig = [4, 4]

[audio]
sample_rate = 48000
bit_depth = 24
channels = 2

[[layer]]
name = "Teto UTAU verse"
engine = "utau"
source = "renders/utau_*.wav"
cue = "1.1.1"
color = 12

[[layer]]
name = "Teto SV chorus"
engine = "synthv"
source = "renders/sv_chorus.wav"
cue = "17.1.1"
lead_in_seconds = -0.5
gain_db = -3.0
color = 20

[[layer]]
name = "Teto VOICEPEAK line"
engine = "voicepeak"
source = "renders/vp.wav"
cue = "9.3.1"
lead_in_seconds = 0.25
"""


def write_wav(path: Path, seconds: float, rate: int = 44100, channels: int = 1) -> None:
    """A silent PCM-16 WAV of the given length, for ffmpeg to chew on."""
    frames = int(seconds * rate)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(struct.pack("<h", 0) * frames * channels)


class Fixture(unittest.TestCase):
    """Common temporary project: manifest, renders, and a gzipped set."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "renders").mkdir()
        write_wav(self.root / "renders" / "utau_v1.wav", 2.0)
        write_wav(self.root / "renders" / "utau_v2.wav", 3.0)  # newer: must win
        write_wav(self.root / "renders" / "sv_chorus.wav", 4.0, rate=48000, channels=2)
        write_wav(self.root / "renders" / "vp.wav", 1.0)
        self.manifest_path = self.root / "song.toml"
        self.manifest_path.write_text(MANIFEST)
        self.set_path = self.root / "song.als"
        self.set_path.write_bytes(gzip.compress(SYNTHETIC_SET.encode()))

    def tearDown(self) -> None:
        self.tmp.cleanup()


class TestManifest(Fixture):
    def test_loads_and_validates(self) -> None:
        m = mf.load(self.manifest_path)
        self.assertEqual(m.song.tempo_bpm, 176.0)
        self.assertEqual(m.layer_names(), ["Teto UTAU verse", "Teto SV chorus", "Teto VOICEPEAK line"])

    def test_cue_arithmetic(self) -> None:
        song = mf.Song("t", 120.0, (4, 4))
        self.assertEqual(mf.cue_to_beats("1.1.1", song), 0.0)
        self.assertEqual(mf.cue_to_beats("17.1.1", song), 64.0)
        self.assertEqual(mf.cue_to_beats("9.3.1", song), 34.0)
        self.assertEqual(mf.cue_to_beats("1.1.3", song), 0.5)
        # 6/8: a displayed beat is an eighth note = 0.5 quarter-note beats.
        six_eight = mf.Song("t", 120.0, (6, 8))
        self.assertEqual(mf.cue_to_beats("2.1.1", six_eight), 3.0)
        self.assertAlmostEqual(mf.seconds_to_beats(30.0, song), 60.0)

    def test_rejects_bad_engine_and_cue(self) -> None:
        bad = self.root / "bad.toml"
        bad.write_text('[song]\ntitle="x"\ntempo_bpm=120\n[[layer]]\nname="a"\nengine="melodyne"\nsource="a.wav"\n')
        with self.assertRaises(mf.ManifestError):
            mf.load(bad)
        with self.assertRaises(mf.ManifestError):
            mf.parse_cue("0.1.1")


class TestCollect(Fixture):
    def test_glob_newest_wins_and_measures(self) -> None:
        m = mf.load(self.manifest_path)
        newest = self.root / "renders" / "utau_v2.wav"
        import os, time
        os.utime(newest, (time.time() + 10, time.time() + 10))  # make v2 strictly newest
        stem = engines.collect(m.layers[0], self.root)
        self.assertEqual(stem.path.name, "utau_v2.wav")
        self.assertEqual((stem.sample_rate, stem.channels, stem.bit_depth), (44100, 1, 16))
        self.assertAlmostEqual(stem.duration_seconds, 3.0)
        self.assertEqual(stem.implicit_start, 0.0)

    def test_lead_in_flows_to_implicit_start(self) -> None:
        m = mf.load(self.manifest_path)
        self.assertEqual(engines.collect(m.layers[1], self.root).implicit_start, -0.5)
        self.assertEqual(engines.collect(m.layers[2], self.root).implicit_start, 0.25)

    def test_missing_source_is_a_collect_error(self) -> None:
        layer = mf.Layer("ghost", "generic", "renders/nope.wav")
        with self.assertRaises(engines.CollectError):
            engines.collect(layer, self.root)


class TestConform(Fixture):
    def test_contract_pad_and_trim(self) -> None:
        m = mf.load(self.manifest_path)
        stems = [engines.collect(layer, self.root) for layer in m.layers]
        out = [normalize.conform(s, m.song, m.audio, self.root / "Stems") for s in stems]
        for c in out:
            rate, ch, bits, _ = engines.probe_wav(c.path)
            self.assertEqual((rate, ch, bits), (48000, 2, 24))
        # SV chorus: 4.0 s padded by 0.5 s → 4.5 s
        self.assertAlmostEqual(out[1].duration_seconds, 4.5, places=2)
        # VOICEPEAK: 1.0 s trimmed by 0.25 s → 0.75 s
        self.assertAlmostEqual(out[2].duration_seconds, 0.75, places=2)
        # Idempotent: same input → same path, no second file
        again = normalize.conform(stems[1], m.song, m.audio, self.root / "Stems")
        self.assertEqual(again.path, out[1].path)
        self.assertEqual(len(list(out[1].path.parent.glob("*.wav"))), 1)


class TestInject(Fixture):
    def _run(self) -> tuple[ET.ElementTree, list[als.InjectionReport]]:
        m = mf.load(self.manifest_path)
        stems = [engines.collect(layer, self.root) for layer in m.layers]
        conformed = [normalize.conform(s, m.song, m.audio, self.root / "Samples" / "Kalavinka") for s in stems]
        reports, backup, tempo = als.inject(self.set_path, m, conformed)
        self.assertEqual(tempo, 176.0)
        self.assertIsNotNone(backup)
        return als.read_set(self.set_path), reports

    def test_creates_tracks_before_returns_with_fresh_ids(self) -> None:
        tree, reports = self._run()
        tags = [t.tag for t in tree.getroot().find("LiveSet/Tracks")]
        self.assertEqual(tags[-1], "ReturnTrack")
        self.assertEqual(tags.count("AudioTrack"), 4)  # template + 3 layers
        names = [als.track_name(t) for t in tree.getroot().find("LiveSet/Tracks")]
        self.assertIn("Teto SV chorus", names)
        ids = [int(t.get("Id")) for t in tree.getroot().find("LiveSet/Tracks")]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual([r.action for r in reports], ["created"] * 3)

    def test_pointees_remapped_and_counter_advanced(self) -> None:
        tree, _ = self._run()
        live_set = tree.getroot().find("LiveSet")
        pointee_ids = [
            int(e.get("Id")) for e in live_set.iter()
            if e.tag.endswith("Target") and "Id" in e.attrib
        ]
        self.assertEqual(len(pointee_ids), len(set(pointee_ids)))
        # 3 pointees per clone × 3 clones = 9 issued from 30000
        self.assertEqual(int(live_set.find("NextPointeeId").get("Value")), 30009)
        # The envelope reference inside each clone follows its Volume target
        for track in live_set.find("Tracks").findall("AudioTrack"):
            if als.track_name(track) == "KALAVINKA":
                continue
            ref = int(track.find(".//PointeeId").get("Value"))
            volume_target = int(track.find(".//Volume/AutomationTarget").get("Id"))
            self.assertEqual(ref, volume_target)
        # Template itself untouched
        template = als.find_track(tree, "KALAVINKA")
        self.assertEqual(template.find(".//Volume/AutomationTarget").get("Id"), "20001")

    def test_clip_placement_and_sample_ref(self) -> None:
        tree, reports = self._run()
        chorus = als.find_track(tree, "Teto SV chorus")
        clip = chorus.find(".//Events/AudioClip")
        self.assertEqual(clip.get("Time"), "64")
        self.assertEqual(clip.find("CurrentStart").get("Value"), "64")
        length = 4.5 * 176 / 60  # seconds → beats
        self.assertAlmostEqual(float(clip.find("CurrentEnd").get("Value")), 64 + length, places=2)
        self.assertAlmostEqual(float(clip.find("Loop/LoopEnd").get("Value")), length, places=2)
        self.assertEqual(clip.find("IsWarped").get("Value"), "false")
        self.assertEqual(clip.find("Color").get("Value"), "20")
        file_ref = clip.find("SampleRef/FileRef")
        self.assertTrue(file_ref.find("RelativePath").get("Value").startswith("Samples/Kalavinka/"))
        self.assertEqual(clip.find("SampleRef/DefaultSampleRate").get("Value"), "48000")
        markers = clip.findall("WarpMarkers/WarpMarker")
        self.assertEqual(len(markers), 2)

    def test_second_sync_replaces_rather_than_duplicates(self) -> None:
        self._run()
        tree, reports = self._run()
        self.assertEqual([r.action for r in reports], ["replaced"] * 3)
        tags = [t.tag for t in tree.getroot().find("LiveSet/Tracks")]
        self.assertEqual(tags.count("AudioTrack"), 4)
        chorus = als.find_track(tree, "Teto SV chorus")
        self.assertEqual(len(chorus.findall(".//Events/AudioClip")), 1)

    def test_missing_template_is_a_clear_error(self) -> None:
        m = mf.load(self.manifest_path)
        with self.assertRaises(als.InjectError) as caught:
            als.inject(self.set_path, m, [], template_name="NOPE")
        self.assertIn("NOPE", str(caught.exception))

    def test_written_set_is_gzip_with_declaration(self) -> None:
        self._run()
        raw = self.set_path.read_bytes()
        self.assertEqual(raw[:2], b"\x1f\x8b")
        self.assertTrue(gzip.decompress(raw).startswith(b"<?xml version='1.0' encoding='UTF-8'?>"))


if __name__ == "__main__":
    unittest.main()
