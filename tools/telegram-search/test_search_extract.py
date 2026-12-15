import unittest
from search_extract import public_peer_rows

class SearchExtractionTests(unittest.TestCase):
    def test_result_order_not_entity_order(self):
        entities = {1: {"username": "channel_one", "broadcast": True}, 2: {"username": "channel_two", "megagroup": True}}
        self.assertEqual([r["username"] for r in public_peer_rows([2, 1], entities)], ["channel_two", "channel_one"])

    def test_private_missing_and_duplicates_excluded(self):
        entities = {1: {"username": "channel_one", "broadcast": True}, 2: {"broadcast": True}, 3: {"username": "individual_user"}}
        self.assertEqual(public_peer_rows([2, 9, 3, 1, 1], entities), [{"username": "channel_one", "title": ""}])

    def test_top_ten_limit(self):
        entities = {i: {"username": "channel_" + str(i), "broadcast": True} for i in range(20)}
        self.assertEqual(len(public_peer_rows(list(range(20)), entities)), 10)

    def test_no_results_are_not_fabricated(self):
        self.assertEqual(public_peer_rows([], {}), [])

if __name__ == "__main__":
    unittest.main()