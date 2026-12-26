"""Run with: python3 -m unittest discover tests   (places no calls; the clock is simulated)"""
import os, sys, tempfile, unittest

os.environ.update(NUDGE_TOKEN="0123456789abcdef", CALL_CMD="/bin/false", DATA_DIR=tempfile.mkdtemp())
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import tiktok_nudge as tn


class Rules(unittest.TestCase):
    def setUp(self):
        self.now, self.calls = 1_800_000_000.0, []
        self.t0 = self.now
        tn.time.time = lambda: self.now
        tn.fire = lambda n, m, test: self.calls.append(round((self.now - self.t0) / 60, 1))
        tn.state.update(opened=None, closed=0.0, pass_until=0.0, test_until=0.0, orphan_close=0.0, used=0.0,
                        since=0.0, mark=0.0, due=None, calls=0, called_at=0.0, last_buzz=0.0)

        class Now:                       # run a "thread" at once, so the call is recorded at the right time
            def __init__(self, target, args=(), **kw): self.go = lambda: target(*args)
            def start(self): self.go()
        self.thread, tn.threading.Thread = tn.threading.Thread, Now

    def tearDown(self):
        tn.threading.Thread = self.thread

    def at(self, minute, what=None):
        """Let time pass to `minute`, ticking as the service does, then send one ping."""
        while self.now < self.t0 + minute * 60:
            self.now = min(self.now + tn.TICK, self.t0 + minute * 60)
            tn.tick()
        return what() if what else None

    def test_calls_at_ten_and_after_five_more(self):
        self.at(0, tn.do_open)
        for m in (5.5, 10.8, 15.9, 21):
            self.at(m, tn.do_buzz)
        self.at(30)
        self.assertEqual(len(self.calls), 2)
        self.assertAlmostEqual(self.calls[0], 10.8, delta=0.2)
        self.assertGreaterEqual(self.calls[1] - self.calls[0], 5)

    def test_call_is_timed_when_an_alert_comes_shortly_before(self):
        self.at(0, tn.do_open)
        self.at(7.4, tn.do_buzz)
        self.at(12)
        self.assertEqual(len(self.calls), 1)
        self.assertAlmostEqual(self.calls[0], 10, delta=0.2)

    def test_locked_phone_is_not_called(self):
        self.at(0, tn.do_open)
        self.at(120)                     # locked with TikTok in front: no close, but no alerts either
        self.assertEqual(self.calls, [])

    def test_one_lost_alert_still_counts(self):
        self.at(0, tn.do_open)
        self.at(5.2, tn.do_buzz)
        self.at(15.2, tn.do_buzz)        # the alert at about 10 never came
        self.assertEqual(self.calls, [15.2])

    def test_a_real_break_starts_over(self):
        self.at(0, tn.do_open)
        self.at(5.2, tn.do_buzz)
        self.at(6, tn.do_close)
        self.at(12, tn.do_open)
        self.at(17.2, tn.do_buzz)
        self.at(19)
        self.assertEqual(self.calls, [])

    def test_a_short_close_only_pauses(self):
        self.at(0, tn.do_open)
        self.at(7, tn.do_buzz)
        self.at(8, tn.do_close)
        self.at(10, tn.do_open)
        self.at(13)
        self.assertEqual(len(self.calls), 1)
        self.assertAlmostEqual(self.calls[0], 12, delta=0.2)

    def test_pass_stops_calls(self):
        self.at(0, lambda: tn.do_pass(45))
        self.at(0, tn.do_open)
        for m in (5.5, 10.8, 15.9):
            self.at(m, tn.do_buzz)
        self.assertEqual(self.calls, [])

    def test_two_calls_at_most(self):
        self.at(0, tn.do_open)
        for m in range(5, 60, 5):
            self.at(m + 0.5, tn.do_buzz)
        self.assertEqual(len(self.calls), 2)


if __name__ == "__main__":
    unittest.main()
