from datetime import datetime, timezone
from flask import Blueprint, request, jsonify, current_app, session, abort, render_template, redirect, url_for
from itsdangerous import URLSafeTimedSerializer
from bson import ObjectId
import secrets
import hmac

def school_id(student):
    return str(student.get('school_id') or 'SCHOOL001')

def stamp():
    return datetime.now(timezone.utc).isoformat()

def clean(value, limit):
    return value.strip()[:limit] if isinstance(value, str) else ''
from db import master_col
communication_bp = Blueprint('parent_communication', __name__)

from parent_identity import active_parent as identity

@communication_bp.route('/api/parent/communication/<kind>', methods=['GET', 'POST'])
def communication(kind):
    student = identity()
    if student is None:
        return jsonify(success=False, message='Please login again'), 401
    db = master_col.database
    scope = {'school_id': school_id(student), 'academic_session': student['academic_session']}
    if kind in ('notice', 'circular') and request.method == 'GET':
        query = dict(scope, kind=kind, active=True, **{'$or': [{'class': ''}, {'class': 'all'}, {'class': 'All'}, {'class': str(student.get('class') or student.get('class_id') or '')}]})
        rows = list(db['school_announcements'].find(query, {'_id':0,'title':1,'body':1,'created':1}).sort('created', -1).limit(200))
    elif kind == 'chat':
        query = dict(scope, student_id=str(student['_id']))
        if request.method == 'POST':
            data=request.get_json(silent=True)
            body=clean(data.get('body'),2000) if isinstance(data,dict) else ''
            if not body:
                return jsonify(success=False, message='Message required'), 400
            db['school_messages'].insert_one(dict(query, body=body, sender='parent', created=stamp(), read=False))
            return jsonify(success=True), 201
        rows = list(db['school_messages'].find(query, {'_id':0,'body':1,'sender':1,'created':1}).sort('created', -1).limit(200))[::-1]
        db['school_messages'].update_many(dict(query, sender='school', read=False), {'$set':{'read':True}})
    else:
        return jsonify(success=False, message='Invalid request'), 404
    return jsonify(success=True, items=rows)
