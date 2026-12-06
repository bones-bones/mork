from discord import Member

import hc_constants


def is_admin(member: Member):
    return member.get_role(hc_constants.ADMIN) is not None


def is_veto(member: Member):
    return (
        member.get_role(hc_constants.VETO_COUNCIL) is not None
        or member.get_role(hc_constants.VETO_COUNCIL_2) is not None
        or member.get_role(hc_constants.VETO_COUNCIL_PORTAL) is not None
    )


def can_instaerrata(member: Member) -> bool:
    return is_admin(member) or member.get_role(hc_constants.INSTAERRATA_REVIEW) is not None


def can_scube_lair_medal(member: Member) -> bool:
    return is_admin(member) or member.get_role(hc_constants.VIZIER) is not None
