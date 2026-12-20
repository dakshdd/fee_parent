"""Shared parent security, session configuration and scoped photo delivery."""
import hashlib
import hmac
import os
import secrets
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

def configure(app):
    value=os.getenv("FLASK_SECRET_KEY","").strip()
    if not value or value in ("change-this-secret-key","dev_secret","dev-secret","default_secret"):
        path=Path(os.getenv("SGN_PARENT_SECRET_FILE",str(Path(__file__).resolve().parent/".sgn_parent_session_key")))
        path.parent.mkdir(parents=True,exist_ok=True)
        try:
            fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
            with os.fdopen(fd,"w",encoding="ascii") as f:
                f.write(secrets.token_hex(32));f.flush();os.fsync(f.fileno())
        except FileExistsError:pass
        for _ in range(50):
            value=path.read_text(encoding="ascii").strip()
            if len(value)>=64:break
            time.sleep(.02)
        else:raise RuntimeError("Set a persistent private FLASK_SECRET_KEY.")
    app.secret_key=value
    app.config.update(SESSION_COOKIE_HTTPONLY=True,SESSION_COOKIE_SAMESITE="Lax",MAX_CONTENT_LENGTH=1024*1024)
    if os.getenv("RENDER","").lower()=="true" or os.getenv("PARENT_HTTPS","").lower()=="true":
        app.config["SESSION_COOKIE_SECURE"]=True

def login_csrf():
    from flask import session
    return session.setdefault("parent_login_csrf",secrets.token_urlsafe(32))

def check_login_csrf():
    from flask import request,session,abort
    expected=session.get("parent_login_csrf","")
    supplied=request.form.get("csrf","")
    if not expected or not supplied or not supplied.isascii() or not hmac.compare_digest(expected,supplied):abort(403)

_ttl_ready=False
def login_attempt(db, adm):
    from pymongo import ReturnDocument
    from pymongo.errors import PyMongoError
    from flask import abort
    if not isinstance(adm,str) or not adm.strip() or len(adm)>128:abort(400)
    now=datetime.now(timezone.utc)
    key=hashlib.sha256(adm.casefold().encode()).hexdigest()+":"+str(int(now.timestamp())//900)
    global _ttl_ready
    if not _ttl_ready:
        try:db.parent_login_attempts.create_index("expires_at",expireAfterSeconds=0);_ttl_ready=True
        except PyMongoError:pass
    try:
        row=db.parent_login_attempts.find_one_and_update({"_id":key},{"$inc":{"count":1},"$setOnInsert":{"expires_at":now+timedelta(hours=1)}},upsert=True,return_document=ReturnDocument.AFTER)
    except PyMongoError:abort(503)
    if not row or row.get("count",0)>12:abort(429)
    return key

def login_success(db,key):
    from pymongo.errors import PyMongoError
    try:db.parent_login_attempts.delete_one({"_id":key})
    except PyMongoError:pass

def verify_password(student,pwd):
    from werkzeug.security import check_password_hash
    if not student or not student.get("password_hash") or not isinstance(pwd,str) or not pwd or len(pwd)>512:return False
    try:return check_password_hash(student["password_hash"],pwd)
    except (ValueError,TypeError):return False

def identity_claim(student):
    return {"adm_code":student["adm_code"],"school_id":student["school_id"],"academic_session":student["academic_session"],"student_id":str(student["_id"]),"revision":hashlib.sha256(str(student.get("password_hash","")).encode()).hexdigest()}

def same_identity(student,claim):
    if not student or not student.get("password_hash") or not isinstance(claim,dict):return False
    expected=identity_claim(student)
    return all(isinstance(claim.get(k),str) and hmac.compare_digest(v.encode(),claim[k].encode()) for k,v in expected.items())

def photo_marker(student):
    # Keep the existing mobile Mongo photo marker protocol even for old local
    # uploads; the protected photo endpoint serves either file or Mongo photo.
    return "mongodb:"+student["adm_code"] if student.get("photo") else ""

def photo_response(db,student):
    from flask import abort, send_file
    from io import BytesIO
    if not student or not student.get("photo"):abort(404)
    adm=student["adm_code"]
    if db.student_sessions.find_one({"adm_code":adm,"school_id":{"$ne":student["school_id"]}},{"_id":1}):abort(404)
    value=str(student["photo"]).replace("\\","/")
    doc=db.students_photos.find_one({"_id":adm})
    if doc and doc.get("photo"):
        response=send_file(BytesIO(bytes(doc["photo"])),mimetype="image/jpeg",max_age=0)
    else:
        for prefix in ("/static/uploads/","static/uploads/","uploads/"):
            if value.startswith(prefix):value=value[len(prefix):];break
        if "/" in value or ":" in value or value in ("",".",".."):abort(404)
        root=(Path(__file__).resolve().parent/"static"/"uploads").resolve()
        path=root/value
        if path.suffix.lower() not in (".jpg",".jpeg",".png",".webp",".gif") or path.is_symlink() or not path.is_file() or path.resolve().parent!=root:abort(404)
        response=send_file(path,max_age=0)
    response.headers.update({"Cache-Control":"private, no-store","X-Content-Type-Options":"nosniff"})
    return response
