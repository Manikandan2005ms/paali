"""Pure logic: no AWS needed."""

import unittest

from paali import frost, offsets, turns
from paali.clock import to_hhmm, to_min
from paali.scheduler import Job, clock_at, powered_segments, schedule


class Clock(unittest.TestCase):
    def test_night_is_one_rising_number(self):
        self.assertLess(to_min("17:00"), to_min("23:59"))
        self.assertLess(to_min("23:59"), to_min("00:00"))
        self.assertLess(to_min("00:00"), to_min("07:00"))
        self.assertEqual(to_hhmm(to_min("02:05")), "02:05")


class Scheduler(unittest.TestCase):
    def test_beats_greedy_by_value(self):
        jobs = [Job("a", 200, 200, 100), Job("b", 100, 200, 60), Job("c", 100, 200, 60)]
        order, value = schedule(jobs)      # greedy would take "a" and stop at 100
        self.assertEqual(sorted(order), ["b", "c"])
        self.assertEqual(value, 120)

    def test_respects_each_deadline(self):
        jobs = [Job("late", 100, 300, 50), Job("early", 100, 100, 50)]
        self.assertEqual(schedule(jobs)[0], ["early", "late"])

    def test_impossible_job_is_left_out(self):
        self.assertEqual(schedule([Job("x", 120, 60, 999)]), ([], 0.0))

    def test_committed_pump_time_counts(self):
        self.assertEqual(schedule([Job("x", 100, 150, 1)], start=60)[0], [])

    def test_power_cut_splits_the_window(self):
        segments = powered_segments([(660, 1020)], [(840, 910)], 700)
        self.assertEqual(segments, [(700, 840), (910, 1020)])
        self.assertEqual(clock_at(segments, 140, True), 910)     # next start is after the cut
        self.assertEqual(clock_at(segments, 140, False), 840)    # a finish can touch it


class Frost(unittest.TestCase):
    forecast = [(300, 18.0), (660, 10.0), (1140, 4.0)]

    def test_forecast_alone_looks_safe(self):
        self.assertEqual(frost.assess(self.forecast, "mustard", 1.0, 0.0, 300)["status"], "SAFE")

    def test_a_reading_shifts_the_whole_night(self):
        correction = frost.night_correction(
            self.forecast, [{"fieldId": "f", "minute": 300, "tempC": 11.0}], {"f": 1.5})
        self.assertGreater(correction, 4.0)
        self.assertNotEqual(frost.assess(self.forecast, "potato", 1.8, correction, 300)["status"], "SAFE")

    def test_far_below_zero_is_beyond_saving(self):
        self.assertEqual(frost.assess(self.forecast, "potato", 9.0, 0.0, 300)["status"], "BEYOND")


class Offsets(unittest.TestCase):
    def setUp(self):
        self.prior = offsets.prior(2.0)

    def test_grid_has_49_steps(self):
        self.assertEqual(len(offsets.GRID), 49)

    def test_yes_means_colder_and_no_means_warmer(self):
        start = offsets.mean(self.prior)
        self.assertGreater(offsets.mean(offsets.update_frost(self.prior, True, 2.0)), start)
        self.assertLess(offsets.mean(offsets.update_frost(self.prior, False, 2.0)), start)

    def test_one_wrong_tap_does_little_harm(self):
        probs = self.prior
        for _ in range(4):
            probs = offsets.update_frost(probs, True, 2.0)
        settled = offsets.mean(probs)
        self.assertLess(settled - offsets.mean(offsets.update_frost(probs, False, 2.0)), 1.0)

    def test_a_reading_counts_for_more_than_an_answer(self):
        by_answer = offsets.update_frost(self.prior, True, 2.0)
        by_reading = offsets.update_reading(self.prior, reading_c=-1.0, reference_c=2.0)
        self.assertLess(offsets.spread(by_reading), offsets.spread(by_answer))


class Turns(unittest.TestCase):
    def test_only_listed_moves(self):
        self.assertEqual(turns.move(turns.PLANNED, turns.CALLED), turns.CALLED)
        with self.assertRaises(turns.IllegalMove):
            turns.move(turns.PLANNED, turns.WATERING)
        with self.assertRaises(turns.IllegalMove):
            turns.move(turns.DONE, turns.PLANNED)


if __name__ == "__main__":
    unittest.main()
