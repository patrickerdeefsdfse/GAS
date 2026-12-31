"""Match MES distributor evidence to a single ERP product variant without changing master IDs."""
import re
import unicodedata

ITEM_STOP = "MES 分销商已匹配，ERP 物料状态为 2，暂不下发"
MODEL_STOP = "MES 分销商已匹配，ERP 厂家型号已停用，暂不下发"
BASIC_ITEM = "verified-item-basics"


def spelling(text):
    """Formatting of a model or brand, never of an item or supplier CODE."""
    text = unicodedata.normalize("NFKC", text or "").strip()
    return re.sub(r"\s*([\\/])\s*", r"\1", text)


def model_label(text):
    value = spelling(text)
    return "" if value == "/" else value


def equivalent(candidates, *, allow_unnamed=False):
    # Distinct catalogue rows are interchangeable only if *all* identity
    # fields apart from the internal row ID match. A missing model label
    # is only usable when the whole maker group has no named variant.
    if len(candidates) < 2:
        return True
    def key(r):
        return (r.get("item"),r.get("part_id"),r.get("manufacturer_code"),
                r.get("manufacturer_id"),r.get("organization") or "",
                r.get("brand") or "",model_label(r.get("model_name")))
    identity = key(candidates[0])
    return (all(identity[:4]) and (bool(identity[-1]) or allow_unnamed and len({r.get("active") for r in candidates})==1)
            and all(key(r)==identity and r.get("model_id") for r in candidates)
            and len({r["model_id"] for r in candidates})==len(candidates))


def choose_model(models, label, *, known_id="", allow_variant=False):
    """A confirmed item, distributor and maker may have different MES spelling.

    Prefer the current ERP model. On duplicate IDs, keep a previously linked
    active ID, then prefer the newest ERP update (not receipt order). Never
    guess between different variants, or switch a stopped model to another.
    """
    matches = [m for m in models if model_label(m.get("model_name"))==label]
    if not matches and allow_variant and label:
        # Only for a uniquely evidenced distributor offer, never a stop,
        # a reactivation, a blank model or a maker with competing variants.
        matches = [m for m in models if m.get("active") is True and model_label(m.get("model_name"))]
    if not matches or (not label and len(models)!=len(matches)) or not equivalent(matches, allow_unnamed=not label):
        return None
    active = [m for m in matches if m.get("active") is True]
    if known_id:
        return next((m for m in matches if m.get("model_id")==known_id),None)
    pool = active or matches
    return max(pool,key=lambda m:(m.get("updated_at") or "",m.get("model_id") or ""))
