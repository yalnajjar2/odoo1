from odoo.tests.common import BaseCase

from ..models.shared_bill import _voyage_axis_ratios


class TestSharedBillAxis(BaseCase):
    def test_native_composite_distribution(self):
        self.assertEqual(_voyage_axis_ratios(
            {'1,3': 20, '1,4': 40, '2,4': 40}, {1: 8, 2: 8, 3: 9, 4: 9}, 8),
            {1: 60, 2: 40})

    def test_reject_ambiguous_missing_or_ineligible_distribution(self):
        for distribution in (
            {'1,2': 100}, {'1': 99, '2': .9}, {'1,5': 50, '2,4': 50},
            {'1,3,4': 50, '2,4': 50}, {'3': 50, '2,4': 50}, {'1': 100},
            {'1': float('nan'), '2': 5}, {'1': True, '2': 99},
            {'01': 50, '2': 50}, {'1': -25, '2': 125}, {'1': 1e-25, '2': 100},
        ):
            with self.subTest(distribution=distribution), self.assertRaises(ValueError):
                _voyage_axis_ratios(distribution, {1: 8, 2: 8, 3: 9, 4: 9}, 8)
