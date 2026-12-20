"""Shared counter and branding logic. Identical copies in school and parent apps."""
from pymongo import ReturnDocument
import re

PREFIX=re.compile(r"[A-Z][A-Z0-9]{1,14}")
FIELDS=("school_name","address","phone","email","affiliation_no")

def class_key(value):
    return " ".join(str(value or "").strip().casefold().split())

def config(db,sid):
    return db.school_wing_settings.find_one({"_id":sid}) or {"enabled":False,"groups":[],"rev":0}

def find_group(cfg,cls):
    if cfg.get("enabled") is not True:return None
    key=class_key(cls)
    if not key:return None
    matches=[g for g in cfg.get("groups",[]) if key in {class_key(c) for c in g.get("classes",[])}]
    if len(matches)>1:raise ValueError("Overlapping School Group classes; contact Super Admin.")
    return matches[0] if matches else None

def branding(db,student,default=None):
    default=dict(default or {})
    if not student:return default
    g=find_group(config(db,student["school_id"]),student.get("class"))
    if not g:return default
    # Only branding, not fee allocation, banking details, credentials or permissions.
    for k in FIELDS:default[k]=g.get(k,"")
    default["name"]=g["school_name"];default["school_address"]=g["address"];default["school_phone"]=g.get("phone","")
    return default

def allocate(db,student,legacy_counter):
    sid=student["school_id"]
    cfg=config(db,sid)
    g=find_group(cfg,student.get("class"))
    if not g:
        # Preserve the existing REC series for disabled or newly-unmapped classes.
        receipt=legacy_counter()
        return {"receipt_no":receipt,"school_wing_prefix":"","school_wing_label":"Legacy / unassigned"}
    prefix=g["prefix"]
    if not PREFIX.fullmatch(prefix) or prefix=="REC":raise ValueError("Invalid School Group receipt prefix.")
    doc=db.school_wing_counters.find_one_and_update(
        {"_id":prefix,"school_id":sid},
        {"$inc":{"seq":1}},return_document=ReturnDocument.AFTER,upsert=False)
    if not doc:raise ValueError("School Group receipt counter missing. Contact Super Admin; do not collect again.")
    snapshot={k:g.get(k,"") for k in FIELDS}
    snapshot["name"]=snapshot["school_name"]
    snapshot["logo_id"]=g.get("logo_id","")
    # DAKSH GROUP PRINT BRANDING
    return {"receipt_no":f"{prefix}-{doc['seq']:05d}","school_wing_prefix":prefix,"school_wing_label":g["label"],
            "receipt_school_snapshot":snapshot}

def receipt_branding(payment,default):
    # Historical receipts must never be rerouted according to current class.
    return payment.get("receipt_school_snapshot") or default or {}
