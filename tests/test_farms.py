import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from wowah import db, farms


class FarmTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.conn = db.connect(Path(self.dir.name) / "t.db")
        for day in ("2026-12-20", "2026-12-21", "2026-12-22"):
            # item 1 (cloth) sells 100 a day at 50c; item 2 barely sells
            self.conn.execute("INSERT INTO daily VALUES (?,?,?,?,?,?,?,?,?)", (day, "1", 1, 10, 500, 500, 100, 100, 5000))
            self.conn.execute("INSERT INTO daily VALUES (?,?,?,?,?,?,?,?,?)", (day, "2", 2, 10, 100000, 100000, 1, 0, 0))
        self.ref = Path(self.dir.name) / "ref.json"
        self.ref.write_text(json.dumps({"mobs": [{"npc_id": 9, "name": "Ogre", "min_level": 50, "max_level": 51,
            "elite": False, "zone": "Feralas", "spawns": 20, "respawn_s": 300, "coin": 300,
            "drops": {"1": 0.8, "2": 0.01, "3": 0.5}, "skin": {}}],
            "items": {"1": {"name": "Cloth", "quality": 1, "class": 7, "bop": False, "classic_vendor": 10},
                      "2": {"name": "Sword", "quality": 2, "class": 2, "bop": False, "classic_vendor": 2000},
                      "3": {"name": "Tooth", "quality": 0, "class": 15, "bop": False, "classic_vendor": 99}}}))

    def tearDown(self):
        self.conn.close(); self.dir.cleanup()

    def test_values_at_ah_or_vendor(self):
        r = farms.farm_rows(self.conn, {2: 2500}, self.ref)[0]
        self.assertAlmostEqual(r["ah_steady"], round(0.8 * 50 * 0.95))      # sells on the AH
        self.assertEqual(r["vendor"], 25)                                     # Sword: too few sales, Forever vendor
        self.assertEqual(r["vendor_unverified"], round(0.5 * 99))             # Tooth: only a Classic price
        self.assertEqual(r["per_kill"], round(300 + 0.8 * 50 * 0.95 + 25 + 49.5))
        self.assertEqual(r["drops"][0]["item"], "Tooth")


if __name__ == "__main__":
    unittest.main()
