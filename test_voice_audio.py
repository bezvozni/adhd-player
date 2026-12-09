"""voice_audio: the whole-track PANNs answer, with a fake tagger (no model, no network)."""
import contextlib
import sys
import types
import unittest
from unittest.mock import patch

import numpy as np

import voice_audio

LABELS = ["Techno", "Piano", "Silence"] + list(voice_audio.VOICE_CLASSES) + [f"other {i}" for i in range(10)]


class FakeTagger:
    """Per 5 s window: singing in the first window only; always techno, a little piano."""
    def __init__(self):
        self.batches = []

    def inference(self, batch):
        self.batches.append(len(batch))
        probs = np.zeros((len(batch), len(LABELS)), dtype=np.float32)
        probs[:, LABELS.index("Techno")] = 0.6
        probs[:, LABELS.index("Piano")] = 0.1
        for row, window in zip(probs, batch):
            if window[0] > 0.5:   # the test marks the sung window by its first sample
                row[LABELS.index("Singing")] = 0.9
        return probs, np.ones((len(batch), 4), dtype=np.float32)


class VoiceFast(unittest.TestCase):
    def setUp(self):
        self.tagger = FakeTagger()
        patches = [patch.object(voice_audio, "_tagger", self.tagger),
                   patch.dict(sys.modules, {"panns_inference": types.SimpleNamespace(labels=LABELS),
                                             "torch": types.SimpleNamespace(no_grad=contextlib.nullcontext)})]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_shares_voiced_windows_and_sums_energy_against_calm(self):
        window = voice_audio.RATE * voice_audio.WINDOW_S
        samples = np.zeros(window * 20, dtype=np.float32)
        samples[0] = 1.0   # window 0 is sung
        with patch.object(voice_audio, "audio32", return_value=samples):
            result = voice_audio.voice_fast("vid")
        self.assertEqual(result["share"], 0.05)
        self.assertEqual(result["voice_s"], 5.0)
        self.assertEqual(result["duration_s"], 100)
        self.assertAlmostEqual(result["energy"], 0.6, places=4)
        self.assertAlmostEqual(result["calm"], 0.1, places=4)
        self.assertEqual(self.tagger.batches, [16, 4])
        emb = np.frombuffer(result["_emb"], dtype=np.float16)
        self.assertAlmostEqual(float(np.linalg.norm(emb.astype(np.float32))), 1.0, places=2)
        self.assertTrue(voice_audio.energetic(result))

    def test_no_audio_is_none(self):
        with patch.object(voice_audio, "audio32", return_value=None):
            self.assertIsNone(voice_audio.voice_fast("vid"))

    def test_calm_or_weak_tracks_are_not_energetic(self):
        self.assertFalse(voice_audio.energetic({"energy": 0.2, "calm": 0.0}))
        self.assertFalse(voice_audio.energetic({"energy": 0.5, "calm": 0.9}))
        self.assertTrue(voice_audio.energetic({"energy": 0.5, "calm": 0.5}))


if __name__ == "__main__":
    unittest.main()
