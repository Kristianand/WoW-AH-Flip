import tempfile
import unittest
from pathlib import Path

from wowah import db


class AuctionatorImportTest(unittest.TestCase):
    def test_import_once_per_scan(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = db.connect(Path(tmp, "t.db"))
            scan = {"fileSaved": 1797751860000, "realm": "PvP Horde", "scanDay": 2545, "prices": {"14047": 444, "2770": 286}}
            self.assertTrue(db.import_auctionator(conn, scan))
            self.assertFalse(db.import_auctionator(conn, scan))
            self.assertEqual(conn.execute("SELECT COUNT(*), SUM(price) FROM auctionator").fetchone(), (2, 730))
            self.assertEqual(conn.execute("SELECT realm, scan_day, items FROM auctionator_scans").fetchone(),
                             ("PvP Horde", 2545, 2))
            conn.close()


if __name__ == "__main__":
    unittest.main()
