"""
persona.py — #5 (buyer/persona identification) and half of #12
(contact-level, alongside icp_score.py's existing account-level score).

Every firm record carries exactly one contact_role string today (e.g.
"Managing Partner"). That conflates three different buying roles that
matter differently to an outbound motion:

  economic_buyer  -- controls budget, can actually say yes to a purchase
  champion        -- feels the pain day-to-day, will advocate internally
                      but usually can't sign off alone
  user            -- would use the product hands-on, rarely the buyer

In a 2-8 attorney boutique firm these often collapse onto ONE person
(the founder/managing attorney is commonly economic_buyer AND champion
AND user at once) -- that's a real, correctly-identified finding, not a
gap in the classifier. A larger practice with named roles (e.g. "Office
Manager" alongside "Managing Partner") can genuinely separate them.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict

# Role-title heuristics. Ordered narrowest-to-broadest so a title like
# "Founder & Managing Attorney" matches the founder pattern (which
# implies all three buyer roles) rather than just the generic attorney one.
ECONOMIC_BUYER_TITLE_HINTS = [
    "founder", "managing partner", "managing attorney", "owner", "principal",
]
OPERATIONS_TITLE_HINTS = [
    "office manager", "operations manager", "practice manager", "coo",
]
PRACTITIONER_TITLE_HINTS = [
    "attorney", "associate", "counsel", "paralegal",
]


@dataclass
class PersonaAssignment:
    contact_role: str
    is_economic_buyer: bool
    is_champion: bool
    is_user: bool
    reasoning: str

    def as_dict(self) -> dict:
        return asdict(self)


def identify_persona(contact_role: str, firm_size: str = "") -> PersonaAssignment:
    """Pure function: given a contact_role string (and firm_size for
    context, since a 'Managing Attorney' at a solo firm has a different
    persona shape than the same title at a 20-attorney firm), returns
    which buyer role(s) this contact occupies.

    In a solo/boutique firm (the actual target audience -- see
    icp_score.py), the founder/managing-attorney title collapses all
    three roles onto one person: they control the budget, they feel the
    RFE-response pain directly, and they (or whoever they delegate to)
    would be the one actually using a document tool. This is stated
    explicitly in the reasoning rather than left implicit, since it's
    the single most common case in this audience."""
    role_lower = (contact_role or "").lower()
    size_lower = (firm_size or "").lower()
    is_small_firm = any(h in size_lower for h in ("solo", "boutique", "sole practitioner")) or not size_lower

    if any(h in role_lower for h in ECONOMIC_BUYER_TITLE_HINTS):
        if is_small_firm:
            return PersonaAssignment(
                contact_role=contact_role,
                is_economic_buyer=True, is_champion=True, is_user=True,
                reasoning=(
                    f"'{contact_role}' at a solo/boutique firm typically holds all three buyer roles at "
                    "once: controls budget (economic buyer), personally feels RFE/document pain (champion), "
                    "and would use or delegate use of the tool directly (user)."
                ),
            )
        return PersonaAssignment(
            contact_role=contact_role,
            is_economic_buyer=True, is_champion=True, is_user=False,
            reasoning=(
                f"'{contact_role}' controls budget and likely feels the pain (champion), but at a "
                "larger firm is less likely to be the hands-on daily user of a document tool."
            ),
        )

    if any(h in role_lower for h in OPERATIONS_TITLE_HINTS):
        return PersonaAssignment(
            contact_role=contact_role,
            is_economic_buyer=False, is_champion=True, is_user=True,
            reasoning=(
                f"'{contact_role}' typically owns operational tooling decisions day-to-day (champion, "
                "user) but usually needs a partner/owner's sign-off for new spend (not economic buyer)."
            ),
        )

    if any(h in role_lower for h in PRACTITIONER_TITLE_HINTS):
        return PersonaAssignment(
            contact_role=contact_role,
            is_economic_buyer=False, is_champion=False, is_user=True,
            reasoning=(
                f"'{contact_role}' would be a hands-on user of a document tool but is not typically "
                "the budget holder or the internal advocate driving a purchase decision."
            ),
        )

    return PersonaAssignment(
        contact_role=contact_role or "(unspecified)",
        is_economic_buyer=False, is_champion=False, is_user=False,
        reasoning=f"'{contact_role}' does not match a known buyer-role pattern -- persona unresolved, needs manual research.",
    )


def score_contact(firm: dict) -> dict:
    """#12 (contact-level half): a per-contact record distinct from the
    firm/account-level icp_score. Currently one contact per firm record
    (contact_role) -- multi-contact firms would call identify_persona
    once per named contact once the data model tracks more than one."""
    persona = identify_persona(firm.get("contact_role", ""), firm.get("firm_size", ""))
    buyer_role_count = sum([persona.is_economic_buyer, persona.is_champion, persona.is_user])
    # A contact who is ALL THREE roles (the common solo-firm case) is the
    # highest-value single point of contact -- no internal hand-off
    # needed to reach a yes. A contact who is NONE of the three is a
    # dead end for outbound until a better contact is found.
    contact_score = round((buyer_role_count / 3) * 100)
    return {
        "firm_name": firm.get("firm_name"),
        "persona": persona.as_dict(),
        "contact_score": contact_score,
        "is_single_point_of_contact_for_all_roles": buyer_role_count == 3,
    }
