"""Link supervision timing (docs/stage-4.md, 확정 1): P = 5 ticks, three misses."""

import unittest

from fleet.orchestrator.link import DOWN, STARTING, UP, LinkMonitor


def drive(monitor, arrivals, until):
    """Feeds heartbeats arriving at the given ticks (sent one tick earlier) and returns every event."""
    events = []
    for tick in range(until + 1):
        if tick in arrivals:
            event = monitor.heartbeat(tick, tick - 1)
            if event:
                events.append(event)
        events += monitor.check(tick)
    return events


class LinkMonitorTest(unittest.TestCase):
    def test_a_steady_link_never_misses(self):
        monitor = LinkMonitor("MF", period=5, missed_beats=3)
        events = drive(monitor, range(1, 200, 5), 200)
        self.assertEqual([("UP", 1, True)], [(e.kind, e.tick, e.first) for e in events])
        self.assertEqual(UP, monitor.state)

    def test_three_misses_then_down_at_last_rx_plus_1_6_s(self):
        monitor = LinkMonitor("MF", period=5, missed_beats=3)
        arrivals = set(range(1, 192, 5))  # the last heartbeat arrives at tick 191
        events = [e for e in drive(monitor, arrivals, 230) if e.kind != "UP"]
        self.assertEqual([("MISS", 197, 1, 196), ("MISS", 202, 2, 201), ("MISS", 207, 3, 206), ("DOWN", 207, 3, None)],
                         [(e.kind, e.tick, e.missed, e.due) for e in events])
        self.assertEqual((191, 190), (events[-1].last_rx, events[-1].last_sent))
        self.assertEqual(DOWN, monitor.state)

    def test_one_heartbeat_brings_it_back_up(self):
        monitor = LinkMonitor("MF", period=5, missed_beats=3)
        arrivals = set(range(1, 192, 5)) | {396, 401}
        events = drive(monitor, arrivals, 405)
        up = [e for e in events if e.kind == "UP"]
        self.assertEqual([(1, True), (396, False)], [(e.tick, e.first) for e in up])
        self.assertEqual((191, 395), (up[1].last_rx, up[1].sent))

    def test_start_grace_no_down_before_the_allowance_without_a_first_heartbeat(self):
        monitor = LinkMonitor("MF", period=5, missed_beats=3)
        self.assertEqual(STARTING, monitor.state)
        self.assertTrue(monitor.up)  # commands may go out before the first heartbeat
        events = drive(monitor, set(), 20)
        self.assertEqual([("MISS", 6), ("MISS", 11), ("MISS", 16), ("DOWN", 16)], [(e.kind, e.tick) for e in events])

    def test_a_late_first_heartbeat_inside_the_grace_is_fine(self):
        monitor = LinkMonitor("MF", period=5, missed_beats=3)
        events = drive(monitor, {9} | set(range(14, 60, 5)), 60)
        self.assertNotIn("DOWN", [e.kind for e in events])


if __name__ == "__main__":
    unittest.main()
