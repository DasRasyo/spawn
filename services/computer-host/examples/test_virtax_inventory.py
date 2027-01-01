import unittest
from virtax_inventory import summarize


class InventoryTest(unittest.TestCase):
    def setUp(self):
        self.machine = dict(id="m", labels={"project": "a"}, phase="hibernated",
                            shape={"devices": [{"name": "boot", "kind": "block", "disk": "d"}]})
        self.disk = dict(id="d", labels={"project": "a"}, ready=True)

    def test_power_and_storage_are_separate(self):
        self.assertEqual(summarize([self.machine], [self.disk], "a"),
                         dict(total=1, running=0, stopped=0, hibernated=1, other=0, uniqueReadyBootDisks=1))

    def test_other_project_referring_to_same_disk(self):
        other = dict(self.machine, id="b", labels={"project": "b"})
        self.assertEqual(summarize([self.machine, other], [self.disk], "a")["uniqueReadyBootDisks"], 0)

    def test_unavailable_or_unmatched_disks(self):
        for disks in ([], [dict(self.disk, ready=False)], [dict(self.disk, labels={})]):
            self.assertEqual(summarize([self.machine], disks, "a")["uniqueReadyBootDisks"], 0)

    def test_duplicate_inventory(self):
        for ms, ds in (([self.machine]*2, [self.disk]), ([self.machine], [self.disk]*2)):
            with self.assertRaises(ValueError):
                summarize(ms, ds, "a")

    def test_aggregate_only(self):
        self.assertEqual(summarize([dict(self.machine, phase="starting")], [self.disk], "a")["other"], 1)
        self.assertEqual(summarize([self.machine], [self.disk], "b")["total"], 0)
        with self.assertRaises(ValueError):
            summarize([self.machine], [self.disk], "  ")


if __name__ == "__main__":
    unittest.main()
