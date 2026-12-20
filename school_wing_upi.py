"""Select payment recipient from server-scoped class/group. No fallback in group mode."""
from direct_upi_routing import normalize_account, resolve_account
from school_wing_receipts import config, find_group

def resolve(db, record, school):
    cfg=config(db,record["school_id"])
    mode=cfg.get("upi_mode","legacy")
    if mode=="legacy":
        return resolve_account(school,record.get("class"))
    if mode!="active" or cfg.get("enabled") is not True or school.get("direct_upi_enabled") is not True:
        return None
    try:
        group=find_group(cfg,record.get("class"))
    except ValueError:
        return None
    if not group:return None
    accounts=cfg.get("upi_accounts",{})
    if not isinstance(accounts,dict):return None
    verified={}
    for g in cfg.get("groups",[]):
        a=accounts.get(g["prefix"])
        if not isinstance(a,dict):return None
        a=normalize_account(a.get("upi_id"),a.get("upi_name"))
        if not a or a["upi_id"].casefold() in {v["upi_id"].casefold() for v in verified.values()}:return None
        verified[g["prefix"]]=a
    a=verified.get(group["prefix"])
    return {**a,"group":"wing:"+group["prefix"],"group_label":group["label"]} if a else None
