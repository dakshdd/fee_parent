"""One identity verifier for all existing mobile and web endpoints."""
from flask import request,current_app,session
from itsdangerous import URLSafeTimedSerializer,BadSignature
from db import master_col
from parent_security import identity_claim,same_identity

TOKEN_SALT="parent-homework"  # Existing mobile token transport is unchanged.
TOKEN_MAX_AGE=30*86400

def active_student(adm):
    if not isinstance(adm,str) or not adm or len(adm)>128:return None
    db=master_col.database
    matches=[]
    for cfg in db.academic_sessions.find({"status":"Active","start_year":{"$gte":2027}}):
        year=cfg.get("start_year");name=cfg.get("session_name");sid=cfg.get("school_id")
        if not sid or not isinstance(year,int) or name!=f"{year}-{year+1}":continue
        if db.academic_sessions.count_documents({"school_id":sid,"status":"Active"})!=1:continue
        matches.extend(db.student_sessions.find({"adm_code":adm,"school_id":sid,"academic_session":name,"status":"Active"}).limit(2))
        if len(matches)>1:return None
    return matches[0] if len(matches)==1 else None

def verify_claim(claim):
    if not isinstance(claim,dict) or not isinstance(claim.get("adm_code"),str):return None
    student=active_student(claim["adm_code"])
    return student if same_identity(student,claim) else None

def issue_token(student):
    return URLSafeTimedSerializer(current_app.secret_key,salt=TOKEN_SALT).dumps(identity_claim(student))

def active_parent():
    auth=request.headers.get("Authorization","")
    if not auth.startswith("Bearer ") or len(auth)>4096:return None
    try:
        claim=URLSafeTimedSerializer(current_app.secret_key,salt=TOKEN_SALT).loads(auth[7:].strip(),max_age=TOKEN_MAX_AGE)
    except (BadSignature,ValueError,TypeError):return None
    return verify_claim(claim)

def web_parent():
    claim=session.get("parent_identity")
    student=verify_claim(claim)
    if not student:session.clear()
    return student

def start_web_session(student):
    session.clear()
    session["admission_code"]=student["adm_code"]  # Backward-compatible key.
    session["parent_identity"]=identity_claim(student)
