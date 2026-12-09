"""Same title is insufficient to admit a different recording."""
import unittest
import recording_identity as identity


class RecordingIdentityTests(unittest.TestCase):
    def setUp(self):
        self.origin = dict(title='Work (Original Mix)', artists='One, Two', duration_s=200)
        self.match = dict(title='Work (Original Mix)', artists=[{'name': 'Two'}, {'name': 'One'}], duration='3:20')

    def test_full_credits_version_and_duration_agree(self):
        self.assertTrue(identity.compatible(self.origin, self.match))
        for field, value in [('title', 'Work'), ('duration', '2:50'), ('artists', [{'name': 'One'}])]:
            with self.subTest(field=field):
                self.assertFalse(identity.compatible(self.origin, dict(self.match, **{field: value})))

    def test_missing_duration_and_conflicting_isrc_cannot_pass_on_names(self):
        self.assertFalse(identity.compatible(self.origin, dict(self.match, duration=None)))
        left = dict(self.origin, isrc='USAAA2600001')
        self.assertFalse(identity.compatible(left, dict(self.match, isrc='USAAA2600002')))
        self.assertTrue(identity.compatible(left, dict(self.match, duration=None, isrc='USAAA2600001')))

    def test_invalid_durations_are_not_matching_evidence(self):
        for invalid in (None, 0, -1, float('nan'), float('inf'), 'bad'):
            self.assertFalse(identity.compatible(dict(self.origin, duration_s=invalid), self.match))


if __name__ == '__main__':
    unittest.main()
