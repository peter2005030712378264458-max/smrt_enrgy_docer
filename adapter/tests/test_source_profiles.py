from pathlib import Path
import json
import unittest

from adapter.mapping import validate_profile


def example(mode='packets'):
    return json.loads((Path(__file__).parents[1] / 'profiles' / (mode+'-v2.json')).read_text(encoding='utf8'))


class ProfileTests(unittest.TestCase):
    def test_examples(self):
        for mode in ('postgresql', 'documents', 'packets'):
            profile = validate_profile(example(mode))
            self.assertEqual(validate_profile(profile), profile)

    def test_invalid_assignments(self):
        for key, value in [('array', ['x', 'y']), ('array', '$where'), ('time', 'guess'),
                           ('fields', {'ts': 'root.$x', 'sensor_name': 'item.id'}),
                           ('fields', {'ts': 'root.x()', 'sensor_name': 'item.id'})]:
            profile = example()
            profile['datasets']['electricity'][key] = value
            with self.assertRaises(ValueError):
                validate_profile(profile)
        for override in ({'version': 3}, {'sample_seconds': 0}, {'scales': {'pt': -1}}):
            with self.assertRaises(ValueError):
                validate_profile({**example(), **override})
