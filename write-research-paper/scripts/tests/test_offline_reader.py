import unittest

from paper_agent.tools.pdf_reader import extractive_evidence, strip_reference_section


class OfflineReaderTests(unittest.TestCase):
    def test_reference_section_is_not_used_as_evidence(self):
        pages = [
            "Dissolved inorganic carbon fluxes from this estuary varied strongly with river discharge during summer.\n"
            "Our results show that river discharge controlled 80 percent of carbon export in the study period.",
            "3 Conclusion\nRiver carbon flux increased with discharge.\nReferences\n"
            "[1] Smith J (2020) River carbon flux study. Journal of Water 12: 1-10.",
        ]
        cleaned = strip_reference_section(pages)
        self.assertEqual(len(cleaned), 2)
        self.assertNotIn("Smith J", cleaned[1])
        ev = extractive_evidence(pages, ["carbon", "flux", "river", "discharge"])
        self.assertTrue(ev)
        self.assertFalse(any("Smith J" in e["quote"] for e in ev))

    def test_short_acronym_does_not_match_substring(self):
        pages = [
            "indicating values were higher in the surface water column throughout the sampling campaign in this region.",
            "DIC concentrations and carbon export fluxes were measured at every station during the summer survey.",
        ]
        ev = extractive_evidence(pages, ["DIC"], limit=5)
        self.assertTrue(ev)
        self.assertTrue(all("DIC" in e["quote"] for e in ev))


if __name__ == "__main__":
    unittest.main()
