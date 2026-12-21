"""Shared advisory escalation and routing policy for admission and cascade."""


def escalation_reason(assessment: dict, *, rare: bool) -> str | None:
    if assessment["label"] is None:
        return assessment["reason"]
    return "rare_class" if rare else None


def route_prediction(
    first: dict, second: dict | None, audited: bool
) -> tuple[bool | None, str | None]:
    one = first["label"]
    if first["reason"] == "ood":
        return None, "ood"
    if second is None:
        return one, first["reason"]
    two = second["label"]
    if two is None:
        return None, second["reason"]
    if audited and two is True:
        return None, "sampled_contradiction"
    if one is not None and one != two:
        return None, "decisive_conflict"
    return two, None
