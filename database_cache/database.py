from dataclasses import dataclass
from typing import Any

from database_cache.database_utils import fixName
from database_cache.get_closest_name import get_closest_name
from database_cache.setHandling import (
    SetCode,
    allSetsList,
    getAcceptedOrderSet,
    getSet,
    isSetCode,
    splitCardName,
)


@dataclass
class LookupCard:
    setNumMap: dict[SetCode, dict[str, str]]
    setMap: dict[SetCode, list[str]]
    defaultId: str

    def __init__(self, **kwargs):
        # Only assign fields that exist, since python will throw a fit otherwise
        for field in self.__dataclass_fields__:
            setattr(self, field, kwargs.get(field, ""))

    def get(
        self,
        code: SetCode | None = None,
        collector_number: str | None = None,
        noDefault: bool | None = None,
    ):
        default = None if noDefault else self.defaultId
        if not code:
            return default
        if not collector_number:
            try:
                return self.setMap[code][0]
            except (KeyError, IndexError):
                try:
                    return next(iter(self.setNumMap[code].values()))
                except (KeyError, StopIteration):
                    return default
        try:
            numMap = self.setNumMap[code]
            try:
                return numMap[collector_number]
            except KeyError:
                try:
                    return next(iter(numMap.values()))
                except StopIteration:
                    return default
        except KeyError:
            try:
                return self.setMap[code][0]
            except (KeyError, IndexError):
                return default


@dataclass
class SearchCard:
    id: str
    oracle_id: str
    hcid: str
    name: str
    set: SetCode
    collector_number: str
    accepted_order: str
    image: str
    print_image: str | None
    legalities: dict[str, str]
    creators: list[str]
    artists: list[str] | None
    rulings: str
    base_tags: list[str] | None
    oracle_text: str
    card_faces: list[dict[str, Any]] | None
    frame: str | None = None
    frame_effects: list[str] | None = None
    date: str | None = None

    def __init__(self, **kwargs):
        # Only assign fields that exist, since python will throw a fit otherwise
        for field in self.__dataclass_fields__:
            setattr(self, field, kwargs.get(field))


nameMap: dict[str, LookupCard] = {}
""" This maps a name to its individual maps """
aliasMap: dict[str, str] = {}
""" This maps an alias to the name that it is associated with """
hcidMap: dict[str, str] = {}
""" This maps a hcid to the preferred id to use """
idMap: dict[str, SearchCard] = {}
""" Maps card ids to their cards """
oracleMap: dict[str, list[str]] = {}
""" Maps oracle ids to the card ids they are associated with """


def format_card_oracle_text(card: SearchCard) -> str:
    if card.oracle_text:
        return card.oracle_text
    if not card.card_faces:
        return ""
    parts: list[str] = []
    for face in card.card_faces:
        face_text = face.get("oracle_text") or ""
        if not face_text:
            continue
        face_name = face.get("name")
        if face_name and face_name != card.name:
            parts.append(f"{face_name}\n{face_text}")
        else:
            parts.append(face_text)
    return "\n\n".join(parts)


def build_database(serverJSON: dict[str, dict[str, Any]]):
    """Builds mork's local database using data from the server."""
    global nameMap, aliasMap, hcidMap, idMap, oracleMap
    print(f"[db] build_database starting; payload keys: {list(serverJSON.keys())}")
    try:
        name_map_data = serverJSON["nameMap"]
        alias_map_data = serverJSON["aliasMap"]
        hcid_map_data = serverJSON["hcidMap"]
        id_map_data = serverJSON["idMap"]
        oracle_map_data = serverJSON["oracleMap"]
    except KeyError as exc:
        print(f"[db] build_database missing key: {exc}")
        raise

    nameMap = {}
    for name, lookup in name_map_data.items():
        nameMap[name] = LookupCard(**lookup)
    aliasMap = alias_map_data
    hcidMap = hcid_map_data
    idMap = {}
    for id, card in id_map_data.items():
        idMap[id] = SearchCard(**card)
    oracleMap = oracle_map_data
    print(
        "[db] build_database complete: "
        f"{len(idMap)} cards, {len(nameMap)} names, "
        f"{len(aliasMap)} aliases, {len(hcidMap)} hcids"
    )


def _has_masterpiece_effect(effects: Any) -> bool:
    return isinstance(effects, list) and any(
        isinstance(effect, str) and effect.lower() == "masterpiece" for effect in effects
    )


def _is_masterpiece(card: SearchCard) -> bool:
    cur_set = getSet(card.set) if card.set else None
    if cur_set and cur_set.set_type == "masterpiece":
        return True
    if _has_masterpiece_effect(card.frame_effects):
        return True
    if card.card_faces:
        return any(_has_masterpiece_effect(face.get("frame_effects")) for face in card.card_faces)
    return False


def _date_sort_key(card: SearchCard) -> tuple[int, str]:
    if isinstance(card.date, str) and card.date:
        return (0, card.date)
    return (1, "")


def _set_order_sort_key(card: SearchCard) -> int:
    if not card.set:
        return 10**9
    code = getAcceptedOrderSet(card.set) if isSetCode(card.set) else card.set
    try:
        return allSetsList.index(code)
    except ValueError:
        return 10**9


def _accepted_order_sort_key(card: SearchCard) -> tuple[int, str]:
    accepted_order = str(card.accepted_order or "")
    return (
        int(accepted_order) if accepted_order.isdigit() else 10**9,
        card.id,
    )


def _oldest_sort_key(
    card: SearchCard,
) -> tuple[bool, tuple[int, str], int, tuple[int, str]]:
    return (
        _is_masterpiece(card),
        _date_sort_key(card),
        _set_order_sort_key(card),
        _accepted_order_sort_key(card),
    )


def _oldest_id_for_lookup(lookup: LookupCard) -> str:
    all_ids: set[str] = {lookup.defaultId}
    for id_list in lookup.setMap.values():
        all_ids.update(id_list)
    for num_map in lookup.setNumMap.values():
        all_ids.update(num_map.values())

    default_card = idMap.get(lookup.defaultId)
    if not default_card:
        return lookup.defaultId

    oracle_id = default_card.oracle_id
    candidates = [
        card_id
        for card_id in all_ids
        if (card := idMap.get(card_id)) and card.oracle_id == oracle_id
    ]
    if not candidates:
        return lookup.defaultId

    return min(candidates, key=lambda card_id: _oldest_sort_key(idMap[card_id]))


def _get_id_by_set_and_num(
    name: str,
    code: SetCode | None = None,
    collector_number: str | None = None,
    noDefault: bool | None = None,
    *,
    prefer_oldest: bool = False,
):
    if not name:
        return
    if not code and name in hcidMap and name not in ["3", "1984"]:
        return hcidMap.get(name)
    try:
        try:
            lookup = nameMap[name]
        except KeyError:
            lookup = nameMap[aliasMap[name]]
        if not code and prefer_oldest:
            return _oldest_id_for_lookup(lookup)
        return lookup.get(code, collector_number, noDefault)
    except KeyError:
        return


def yieldAllNames():
    yield from nameMap
    yield from aliasMap
    for hcid in hcidMap:
        if hcid.isdigit():
            yield hcid


def get_id_by_name(text: str):
    return _get_id_by_set_and_num(*splitCardName(fixName(text)))


def get_id_by_fuzzy_name(text: str, *, prefer_oldest: bool = False):
    fixed = fixName(text)
    exact = _get_id_by_set_and_num(*splitCardName(fixed), prefer_oldest=prefer_oldest)
    if exact:
        return exact
    return _get_id_by_set_and_num(
        *splitCardName(get_closest_name(fixed, yieldAllNames())),
        prefer_oldest=prefer_oldest,
    )


def get_id_by_hcid(hcid: str):
    return hcidMap.get(fixName(hcid))


def get_card_by_id(uuid: str):
    return idMap.get(uuid)


def get_cards_by_ids(uuids: list[str]):
    return [idMap[uuid] for uuid in uuids if uuid in idMap]


def get_card_by_name(name: str):
    uuid = get_id_by_name(name)
    if uuid:
        return get_card_by_id(uuid)


def get_card_by_fuzzy_name(name: str, *, prefer_oldest: bool = False):
    uuid = get_id_by_fuzzy_name(name, prefer_oldest=prefer_oldest)
    if uuid:
        return get_card_by_id(uuid)


def get_all_print_ids(oracle_id: str):
    return oracleMap.get(oracle_id)


def get_all_prints(oracle_id: str):
    uuids = get_all_print_ids(oracle_id)
    if uuids:
        return get_cards_by_ids(uuids)


def get_all_prints_by_name(name: str):
    card = get_card_by_name(name)
    if card:
        return get_all_prints(card.oracle_id)


def get_all_prints_by_fuzzy_name(name: str):
    card = get_card_by_fuzzy_name(name)
    if card:
        return get_all_prints(card.oracle_id)


def get_info_by_fuzzy_name(name: str):
    card = get_card_by_fuzzy_name(name)
    if card:
        prints = get_all_prints(card.oracle_id)
        if prints:
            return (card, prints)


def card_name_exists(name: str):
    fixed = fixName(name)
    exact = _get_id_by_set_and_num(*splitCardName(fixed))
    return bool(exact)
