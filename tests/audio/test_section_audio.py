import unittest

import numpy as np

import section_audio


class SectionAudioTests(unittest.TestCase):
    rate = 12000

    def tone(self, hz, seconds):
        return (.25 * np.sin(2 * np.pi * hz * np.arange(round(seconds * self.rate)) / self.rate)).astype('f4')

    def test_periodic_attacks_mark_the_entry_and_isolated_hit_does_not(self):
        samples = np.zeros(self.rate * 14, dtype='f4')
        click = self.tone(160, .08) * np.exp(-np.arange(round(self.rate * .08)) / (.04 * self.rate))
        samples[self.rate:self.rate + len(click)] = click
        self.assertEqual(section_audio.markers(samples, self.rate), [])
        for when in np.arange(6, 10, .5):
            start = round(self.rate * when)
            samples[start:start + len(click)] = click
        accents = [m for m in section_audio.markers(samples, self.rate) if m['kind'] == 'beat_accent']
        self.assertTrue(any(abs(m['offset'] - 6.) <= .06 for m in accents))

    def test_a_repeated_phrase_marks_its_return_after_a_different_passage(self):
        phrase = np.concatenate([self.tone(hz, .5) for hz in (180, 525, 800, 285, 400, 900, 140, 690) * 2])
        middle = self.tone(110, 12)
        samples = np.concatenate([phrase, middle, .8 * phrase])
        result = section_audio.markers(np.stack([samples, samples], axis=1), self.rate)
        repeated = [m for m in result if m['kind'] == 'repeated_section']
        self.assertTrue(any(abs(m['offset'] - 20.) <= 1. for m in repeated), repeated)
        self.assertEqual(result, sorted(result, key=lambda m: m['offset']))
        self.assertTrue(all(0. <= m['strength'] <= 1. for m in result))

    def test_steady_audio_silence_and_invalid_data_have_no_sections(self):
        for samples in (self.tone(300, 35), np.zeros(35 * self.rate), [np.nan] * self.rate * 3, []):
            self.assertEqual(section_audio.markers(samples, self.rate), [])
