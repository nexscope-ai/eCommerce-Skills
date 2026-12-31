"""Check delimited input through each standalone review checker's public parser."""

import runpy
import unittest
from pathlib import Path


CHECKERS = Path(__file__).resolve().parents[1]


class DelimitedReviewTests(unittest.TestCase):
    def test_review_text_and_metadata_stay_in_their_columns(self):
        tsv_header = "content\trating\tverified_purchase\n"
        csv_header = "content,rating,verified_purchase\n"
        samples = [
            (tsv_header + "Good, but too small\t4\ttrue", "Good, but too small"),
            (tsv_header + '"Good,\tbut too small"\t4\ttrue', "Good,\tbut too small"),
            (csv_header + '"Good, but too small",4,true', "Good, but too small"),
        ]
        for platform in ("amazon", "ebay", "walmart"):
            script = CHECKERS / f"{platform}-review-checker" / "scripts" / "parser.py"
            parse_reviews = runpy.run_path(str(script))["parse_reviews"]
            for text, expected in samples:
                with self.subTest(platform=platform, text=text):
                    reviews = parse_reviews(text)
                    self.assertEqual(len(reviews), 1)
                    self.assertEqual(reviews[0].content, expected)
                    self.assertEqual(reviews[0].rating, 4)
                    self.assertIs(reviews[0].verified_purchase, True)


if __name__ == "__main__":
    unittest.main()
