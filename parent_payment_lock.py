"""Shared per-student MongoDB lease for School and Parent payment write paths."""
import hashlib
import secrets
from contextvars import ContextVar
from contextlib import contextmanager
from datetime import datetime,timedelta,timezone

class PaymentBusy(Exception):
    pass

_held=ContextVar('sgn_payment_locks',default=())

@contextmanager
def payment_lock(db,record):
    from pymongo import ReturnDocument
    from pymongo.errors import DuplicateKeyError,PyMongoError
    key=hashlib.sha256((":".join(str(record[k]) for k in ("school_id","academic_session","_id"))).encode()).hexdigest()
    # Nested synchronous recovery of a captured checkout must reuse its lease.
    # No cross-request or cross-student bypass.
    owner=secrets.token_hex(16)
    now=datetime.now(timezone.utc)
    locks=db.parent_payment_locks
    try:
        row=locks.find_one_and_update({"_id":key,"expires_at":{"$lte":now}},
            {"$set":{"owner":owner,"expires_at":now+timedelta(minutes=5)}},
            upsert=True,return_document=ReturnDocument.AFTER)
    except DuplicateKeyError:raise PaymentBusy("Another payment request is being processed. Please wait and refresh.")
    if not row or row.get("owner")!=owner:raise PaymentBusy("Another payment request is being processed. Please wait and refresh.")
    ctx=_held.set((*_held.get(),(id(db.client) if hasattr(db,'client') else id(db),key,owner)))
    try:yield
    finally:
        _held.reset(ctx)
        try:locks.delete_one({"_id":key,"owner":owner})
        except PyMongoError:pass

def held_payment_lock(db,record):
    key=hashlib.sha256((":".join(str(record[k]) for k in ("school_id","academic_session","_id"))).encode()).hexdigest()
    identity=id(db.client) if hasattr(db,'client') else id(db)
    return any(a==identity and b==key for a,b,_ in _held.get())
