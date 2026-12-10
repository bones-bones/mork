"""Tests for preferring original printings over masterpieces in card lookups."""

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
    frame: str = "2015",
    frame_effects: list[str] | None = None,
    card_faces: list[dict] | None = None,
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
        "frame": frame,
        "frame_effects": frame_effects or [],
    }
    if card_faces is not None:
        card["card_faces"] = card_faces
    if date is not None:
        card["date"] = date
    return card


class PreferOriginalOverMasterpieceTests(unittest.TestCase):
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

    def test_prefers_original_over_masterpiece_frame_effect(self) -> None:
        sets = [
            {"id": "1", "code": "HC4", "set_type": "main", "parent_set_code": None},
            {"id": "2", "code": "HBB_4", "set_type": "box", "parent_set_code": "HC4"},
        ]
        cards = [
            _make_card(
                card_id="mp-1",
                set_code="HBB_4",
                accepted_order="1",
                date="2023-01-01",
                frame_effects=["masterpiece"],
            ),
            _make_card(
                card_id="orig-1",
                set_code="HC4",
                accepted_order="250",
                date="2023-06-01",
            ),
        ]
        self._load(cards, sets)

        result = card_database.get_card_by_fuzzy_name("Test Card", prefer_oldest=True)
        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(result.id, "orig-1")

    def test_prefers_original_over_masterpiece_set_type(self) -> None:
        sets = [
            {"id": "1", "code": "HC4", "set_type": "main", "parent_set_code": None},
            {"id": "2", "code": "HBB", "set_type": "masterpiece", "parent_set_code": None},
        ]
        cards = [
            _make_card(
                card_id="mp-1",
                set_code="HBB",
                accepted_order="2",
            ),
            _make_card(
                card_id="orig-1",
                set_code="HC4",
                accepted_order="300",
            ),
        ]
        self._load(cards, sets)

        result = card_database.get_card_by_fuzzy_name("Test Card", prefer_oldest=True)
        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(result.id, "orig-1")

    def test_prefers_original_over_dfc_masterpiece_face(self) -> None:
        sets = [
            {"id": "1", "code": "HC6", "set_type": "main", "parent_set_code": None},
            {"id": "2", "code": "HBB_7", "set_type": "box", "parent_set_code": "HC7"},
        ]
        cards = [
            _make_card(
                card_id="mp-dfc",
                set_code="HBB_7",
                accepted_order="1",
                card_faces=[{"name": "Front", "frame_effects": ["masterpiece"]}],
            ),
            _make_card(
                card_id="orig-dfc",
                set_code="HC6",
                accepted_order="150",
                card_faces=[{"name": "Front", "frame_effects": []}],
            ),
        ]
        self._load(cards, sets)

        result = card_database.get_card_by_fuzzy_name("Test Card", prefer_oldest=True)
        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(result.id, "orig-dfc")

    def test_prefers_older_original_over_newer_reprint_with_lower_ao(self) -> None:
        sets = [
            {"id": "1", "code": "HC2", "set_type": "main", "parent_set_code": None},
            {"id": "2", "code": "HC7", "set_type": "main", "parent_set_code": None},
        ]
        cards = [
            _make_card(
                card_id="reprint-1",
                set_code="HC7",
                accepted_order="5",
                date="2024-05-01",
            ),
            _make_card(
                card_id="orig-1",
                set_code="HC2",
                accepted_order="300",
                date="2021-05-01",
            ),
        ]
        self._load(cards, sets)

        result = card_database.get_card_by_fuzzy_name("Test Card", prefer_oldest=True)
        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(result.id, "orig-1")

    def test_explicit_masterpiece_set_still_returns_masterpiece(self) -> None:
        sets = [
            {"id": "1", "code": "HC4", "set_type": "main", "parent_set_code": None},
            {"id": "2", "code": "HBB_4", "set_type": "masterpiece", "parent_set_code": "HC4"},
        ]
        cards = [
            _make_card(
                card_id="mp-1",
                set_code="HBB_4",
                accepted_order="1",
                frame_effects=["masterpiece"],
            ),
            _make_card(
                card_id="orig-1",
                set_code="HC4",
                accepted_order="250",
            ),
        ]
        self._load(cards, sets)

        result = card_database.get_card_by_fuzzy_name("Test Card | HBB_4", prefer_oldest=True)
        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(result.id, "mp-1")

    def test_masterpiece_only_card_still_resolves(self) -> None:
        sets = [
            {"id": "1", "code": "HBB", "set_type": "masterpiece", "parent_set_code": None},
        ]
        cards = [
            _make_card(
                card_id="mp-only",
                set_code="HBB",
                accepted_order="1",
                frame_effects=["masterpiece"],
            ),
        ]
        self._load(cards, sets)

        result = card_database.get_card_by_fuzzy_name("Test Card", prefer_oldest=True)
        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(result.id, "mp-only")


if __name__ == "__main__":
    unittest.main()
