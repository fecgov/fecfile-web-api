from datetime import date
from django.test import SimpleTestCase
from ..views import is_coverage_valid


class ElectionCycleCoverageValidationTestCase(SimpleTestCase):
    def setUp(self):
        self.cycles = [
            {
                "start_date": date(2023, 1, 1),
                "end_date": date(2024, 12, 31),
            },
            {
                "start_date": date(2025, 1, 1),
                "end_date": date(2026, 12, 31),
            },
        ]

    def test_valid_coverage_with_one_cycle(self):
        self.assertTrue(
            is_coverage_valid(
                date(2023, 6, 1),
                date(2024, 6, 30),
                self.cycles,
            )
        )

    def test_valid_coverage_with_two_cycles(self):
        self.assertTrue(
            is_coverage_valid(
                date(2024, 6, 1),
                date(2025, 6, 30),
                self.cycles,
            )
        )

    def test_invalid_coverage_when_no_cycle_covers_start_date(self):
        self.assertFalse(
            is_coverage_valid(
                date(2022, 1, 1),
                date(2023, 6, 30),
                self.cycles,
            )
        )

    def test_invalid_coverage_when_there_is_a_gap(self):
        cycles = [
            self.cycles[0],
            {
                "start_date": date(2025, 1, 2),
                "end_date": date(2026, 12, 31),
            },
        ]

        self.assertFalse(
            is_coverage_valid(
                date(2024, 6, 1),
                date(2025, 6, 30),
                cycles,
            )
        )

    def test_invalid_coverage_when_more_than_two_cycles_are_required(self):
        cycles = [
            {
                "start_date": date(2022, 1, 1),
                "end_date": date(2022, 12, 31),
            },
            {
                "start_date": date(2023, 1, 1),
                "end_date": date(2023, 12, 31),
            },
            {
                "start_date": date(2024, 1, 1),
                "end_date": date(2024, 12, 31),
            },
        ]

        self.assertFalse(
            is_coverage_valid(
                date(2022, 6, 1),
                date(2024, 6, 30),
                cycles,
            )
        )

    def test_invalid_coverage_when_no_cycles_are_provided(self):
        self.assertFalse(
            is_coverage_valid(
                date(2024, 1, 1),
                date(2024, 12, 31),
                [],
            )
        )

    def test_valid_coverage_when_dates_match_cycle_boundaries(self):
        self.assertTrue(
            is_coverage_valid(
                date(2023, 1, 1),
                date(2024, 12, 31),
                self.cycles,
            )
        )
