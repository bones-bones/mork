"""Tests for preferring the oldest printing in card lookups."""

from __future__ import annotations

import unittest

from database_cache import database as card_database
from database_cache import setHandling
from database_cache.catalog_cache import catalog_to_cache


def _make_card(
    *,
    card_id: str,
    oracle_id: str = "oracle-1",
    name: str = "Test Card",
    set_code: str = "HC4",
    collector_number: str = "1",
    accepted_order: str = "100",
    date: str | None = None,
) -> dict:
    card: dict = {
        "id": card_id,
        "oracle_id": oracle_id,
        "hcid": card_id,
        "name": name,
        "set": set_code,
        "collector_number": collector_number,
        "accepted_order": accepted_order,
        "image": f"https://example.com/{card_id}.png",
        "print_image": None,
        "legalities": {},
        "creators": ["Author"],
        "artists": None,
        "rulings": "",
        "base_tags": None,
        "oracle_text": "",
    }
    if date is not None:
        card["date"] = date
    return card


class PreferOldestPrintingTests(unittest.TestCase):
    def setUp(self) -> None:
        self._orig_set_map = dict(setHandling.setMap)
        self._orig_name_map = dict(card_database.nameMap)
        self._orig_alias_map = dict(card_database.aliasMap)
        self._orig_hcid_map = dict(card_database.hcidMap)
        self._orig_id_map = dict(card_database.idMap)
        self._orig_oracle_map = dict(card_database.oracleMap)

    def tearDown(self) -> None:
        setHandling.setMap = self._orig_set_map
        card_database.nameMap = self._orig_name_map
        card_database.aliasMap = self._orig_alias_map
        card_database.hcidMap = self._orig_hcid_map
        card_database.idMap = self._orig_id_map
        card_database.oracleMap = self._orig_oracle_map

    def _load(self, cards: list[dict], sets: list[dict]) -> None:
        cache = catalog_to_cache(cards, sets=sets)
        card_database.build_database(cache)

    def test_prefers_earlier_date_over_lower_accepted_order(self) -> None:
        sets = [
            {"id": "1", "code": "HC2", "set_type": "main", "parent_set_code": None},
            {"id": "2", "code": "HC7", "set_type": "main", "parent_set_code": None},
        ]
        cards = [
            _make_card(
                card_id="newer-1",
                set_code="HC7",
                accepted_order="1",
                date="2024-05-01",
            ),
            _make_card(
                card_id="older-1",
                set_code="HC2",
                accepted_order="300",
                date="2021-05-01",
            ),
        ]
        self._load(cards, sets)

        result = card_database.get_card_by_fuzzy_name("Test Card", prefer_oldest=True)
        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(result.id, "older-1")

    def test_prefers_earlier_set_when_dates_missing(self) -> None:
        sets = [
            {"id": "1", "code": "HC2", "set_type": "main", "parent_set_code": None},
            {"id": "2", "code": "HC7", "set_type": "main", "parent_set_code": None},
        ]
        cards = [
            _make_card(
                card_id="newer-1",
                set_code="HC7",
                accepted_order="5",
            ),
            _make_card(
                card_id="older-1",
                set_code="HC2",
                accepted_order="300",
            ),
        ]
        self._load(cards, sets)

        result = card_database.get_card_by_fuzzy_name("Test Card", prefer_oldest=True)
        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(result.id, "older-1")

    def test_uses_accepted_order_within_same_set_and_date(self) -> None:
        sets = [
            {"id": "1", "code": "HC4", "set_type": "main", "parent_set_code": None},
        ]
        cards = [
            _make_card(
                card_id="later-in-set",
                set_code="HC4",
                collector_number="200",
                accepted_order="200",
                date="2023-06-01",
            ),
            _make_card(
                card_id="earlier-in-set",
                set_code="HC4",
                collector_number="10",
                accepted_order="10",
                date="2023-06-01",
            ),
        ]
        self._load(cards, sets)

        result = card_database.get_card_by_fuzzy_name("Test Card", prefer_oldest=True)
        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(result.id, "earlier-in-set")

    def test_explicit_set_still_returns_requested_printing(self) -> None:
        sets = [
            {"id": "1", "code": "HC2", "set_type": "main", "parent_set_code": None},
            {"id": "2", "code": "HC7", "set_type": "main", "parent_set_code": None},
        ]
        cards = [
            _make_card(
                card_id="newer-1",
                set_code="HC7",
                accepted_order="1",
                date="2024-05-01",
            ),
            _make_card(
                card_id="older-1",
                set_code="HC2",
                accepted_order="300",
                date="2021-05-01",
            ),
        ]
        self._load(cards, sets)

        result = card_database.get_card_by_fuzzy_name("Test Card | HC7", prefer_oldest=True)
        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(result.id, "newer-1")


if __name__ == "__main__":
    unittest.main()
