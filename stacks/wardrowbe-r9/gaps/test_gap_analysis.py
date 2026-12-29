import unittest
from gap_analysis import analyse, pairs


def item(i, type, color, formality="casual", pattern="solid", season=()):
    return {"id": i, "type": type, "primary_color": color, "formality": formality, "pattern": pattern,
            "season": list(season)}


class GapTest(unittest.TestCase):
    def test_clashing_colors_patterns_formality_and_season(self):
        self.assertFalse(pairs(item(1, "shirt", "red"), item(2, "pants", "green")))
        self.assertFalse(pairs(item(1, "shirt", "black", pattern="plaid"), item(2, "pants", "gray", pattern="striped")))
        self.assertFalse(pairs(item(1, "shirt", "white", "formal"), item(2, "pants", "gray", "very-casual")))
        self.assertFalse(pairs(item(1, "shirt", "white", season=["summer"]), item(2, "pants", "gray", season=["winter"])))
        self.assertTrue(pairs(item(1, "shirt", "red"), item(2, "jeans", "blue")))

    def test_counts_orphans_missing_and_best_purchase(self):
        r = analyse([item(1, "t-shirt", "white"), item(2, "shirt", "black", "business-casual"), item(3, "jeans", "blue")])
        self.assertEqual(len(r["outfits"]), 1)
        self.assertEqual([i["id"] for i in r["orphans"]], [2])
        self.assertEqual(r["missing"], ["shoes", "outer"])
        self.assertEqual(r["best"][0]["type"], "pants")  # smart-casual pants are what rescues the business-casual shirt

    def test_empty_closet(self):
        self.assertEqual(analyse([])["outfits"], [])


if __name__ == "__main__":
    unittest.main()
