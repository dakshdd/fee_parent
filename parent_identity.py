from flask import request, current_app
from itsdangerous import URLSafeTimedSerializer, BadSignature
from db import master_col


def active_parent():
    auth = request.headers.get('Authorization', '')
    if not auth.startswith('Bearer '):
        return None
    try:
        data = URLSafeTimedSerializer(current_app.secret_key, salt='parent-homework').loads(auth[7:].strip(), max_age=30*86400)
    except BadSignature:
        return None
    if not isinstance(data, dict) or not isinstance(data.get('adm_code'), str):
        return None
    adm = data['adm_code'].strip().upper()
    if not adm:
        return None
    db = master_col.database
    matches = []
    for config in db.academic_sessions.find({'status':'Active','start_year':{'$gte':2027}}):
        year = config.get('start_year')
        name = config.get('session_name')
        school = config.get('school_id')
        if not school or not isinstance(year,int) or name != f'{year}-{year+1}':
            continue
        if db.academic_sessions.count_documents({'school_id':school,'status':'Active'}) != 1:
            continue
        matches.extend(db.student_sessions.find({'adm_code':adm,'school_id':school,'academic_session':name,'status':'Active'}).limit(2))
        if len(matches)>1:
            return None
    return matches[0] if len(matches)==1 else None
