import unittest

from src.extraction.extractor import extract_offer


class ExtractorTests(unittest.TestCase):
    def test_extractor_offer(self):
        offer = extract_offer(
            source_url="https://example.com/product",
            extracted_data={
                "product_name": "Test product",
                "price": "1299.99",
                "currency": "RUB",
                "discount": "10%",
                "delivery_conditions": "Delivery in 2 days",
            },
        )
        self.assertEqual(str(offer.price), "1299.99")
        self.assertEqual(offer.currency, "RUB")
