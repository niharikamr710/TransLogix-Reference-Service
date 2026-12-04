import unittest
from datetime import datetime, timedelta, timezone

from agents import correlate, resolve
from contracts import Report, Snapshot, Vehicle

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
PROFILE = Vehicle(hub="BLR", platform="sample", coolant_limit=110)


def report(text):
    return Report(event_id="case1", vehicle_id="truck1", occurred=NOW,
                  kind="driver", text=text)


class TriageEvaluation(unittest.TestCase):
    def test_overheating_recall(self):
        examples = (
            "Engine temperature is very high", "Motor is getting heated",
            "Vehicle is overheating", "Temperature indicator has crossed the red mark",
            "Coolant is boiling", "Engine becomes hot after travelling 50 km",
            "50 km ke baad engine garam",
        )
        for sample in examples:
            with self.subTest(sample=sample):
                self.assertEqual(resolve(report(sample), [])[0], "cooling")

    def test_hard_negatives(self):
        for sample in ("No engine overheating", "Cargo is hot", "Cabin AC is warm",
                       "Engine overheating previously fixed"):
            with self.subTest(sample=sample):
                self.assertEqual(resolve(report(sample), [])[0], "unknown")

    def test_pharma_and_citations(self):
        sample = Snapshot(captured=NOW, trip_id="t1", route_id="r1", cargo="pharma",
                          cargo_c=9, cargo_min_c=2, cargo_max_c=8, coolant_c=115)
        _, findings, missing, actions, hot = correlate(report("engine hot"), PROFILE, [sample])
        self.assertTrue(hot)
        self.assertIn("review_cargo_transfer", actions)
        self.assertEqual(missing, [])
        self.assertTrue(all(item.refs[0].startswith("telemetry/truck1/") for item in findings))

    def test_ecommerce_deadline(self):
        sample = Snapshot(captured=NOW, trip_id="t1", route_id="r1", cargo="ecommerce",
                          eta=NOW+timedelta(hours=3), deadline=NOW+timedelta(hours=2))
        self.assertEqual(correlate(report("delay"), PROFILE, [sample])[3], ["review_delivery_replan"])

    def test_stale_telemetry(self):
        sample = Snapshot(captured=NOW-timedelta(minutes=16), trip_id="t1", route_id="r1",
                          cargo="pharma", cargo_c=20, cargo_min_c=2, cargo_max_c=8)
        self.assertEqual(correlate(report("delay"), PROFILE, [sample])[3], [])


if __name__ == "__main__":
    unittest.main()
