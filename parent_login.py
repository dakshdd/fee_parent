
import os
from transport_schedule import transport_due
from decimal import Decimal, ROUND_HALF_UP
from flask import abort
import secrets
from datetime import datetime, timezone, timedelta, date
from types import SimpleNamespace
from flask import Response
photos = None

import razorpay
from dotenv import load_dotenv
from flask import Flask, render_template, request, redirect, url_for, session, flash, jsonify
from itsdangerous import URLSafeTimedSerializer
from pymongo import ReturnDocument
# DAKSH SCHOOL WING INTEGRATION
from school_wing_receipts import allocate as allocate_wing_receipt, branding as wing_branding
from werkzeug.security import check_password_hash

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

from db import (
    master_col, counters_collection,
    tran_collection as tran_col,
    get_school, attendance_collection
)
from parent_homework import homework_bp
from parent_identity import active_student, active_parent, issue_token, web_parent, start_web_session, verify_claim
from parent_security import configure, login_csrf, check_login_csrf, login_attempt, login_success, verify_password, identity_claim, photo_response, photo_marker
from werkzeug.exceptions import HTTPException
from pymongo.errors import PyMongoError
from parent_payment_lock import payment_lock,PaymentBusy,held_payment_lock
from exam_result_policy import calculate, expected_subjects
import posixpath, hmac, hashlib
photos = master_col.database["students_photos"]



IST = timezone(timedelta(hours=5, minutes=30))
MONTHS = "April May June July August September October November December January February March".split()
LATE_FEE_PER_DAY = 5
DUE_DAY = 10

HEADS = [
    "admission_fee", "annual_fee", "tuition_fee", "transport_fee",
    "devl_fee", "eclass", "science", "computer", "kgarten"
]

app = Flask(__name__)
configure(app)
app.register_blueprint(homework_bp)

@app.context_processor
def parent_context():
    return {"login_csrf":login_csrf}

@app.before_request
def protect_uploads():
    if request.endpoint=="static":
        name=posixpath.normpath(str((request.view_args or {}).get("filename","")).replace("\\","/").lstrip("/"))
        if name.split("/",1)[0].casefold()=="uploads":abort(403)

@app.after_request
def privacy_headers(response):
    if request.endpoint!="static":
        response.headers.update({"Cache-Control":"private, no-store","X-Content-Type-Options":"nosniff","Referrer-Policy":"no-referrer"})
    return response

@app.errorhandler(PyMongoError)
def database_unavailable(error):
    app.logger.warning("Parent database temporarily unavailable")
    if request.path.startswith("/api/") or request.is_json:
        return jsonify(success=False,message="Database temporarily unavailable. Please retry.",error="Database temporarily unavailable. Please retry."),503
    return "School service temporarily unavailable. Please retry shortly.",503

@app.errorhandler(429)
def login_limited(error):
    message="Too many sign-in attempts. Please wait 15 minutes."
    if request.path.startswith("/api/"):return jsonify(success=False,message=message),429
    return message,429

@app.errorhandler(HTTPException)
def parent_http_error(error):
    if request.path.startswith("/api/") or request.is_json:
        message=error.description if isinstance(error.description,str) else "Request not available"
        return jsonify(success=False,error=message,message=message),error.code
    return error

def request_data():
    data=request.get_json(silent=True)
    if data is None:return {}
    if not isinstance(data,dict):abort(400)
    return data

KEY = os.environ.get("RAZORPAY_KEY_ID", "").strip()
SECRET = os.environ.get("RAZORPAY_KEY_SECRET", "").strip()
rz = razorpay.Client(auth=(KEY, SECRET)) if KEY and SECRET else None
WEBHOOK_SECRET=os.environ.get("RAZORPAY_WEBHOOK_SECRET","").strip()


def money(x):
    try:
        return round(float(x or 0), 2)
    except (TypeError, ValueError):
        return 0.0


def school(record=None):
    s = wing_branding(master_col.database,record,get_school(record["school_id"]) if record else get_school())
    return {
        "name": s.get("school_name", ""),
        "address": s.get("address", ""),
        "phone": s.get("phone", ""),
        "email": s.get("email", ""),
        "website": s.get("website", ""),
        "whatsapp": s.get("whatsapp", ""),
        "logo": s.get("logo", "")
    }


def receipt():
    c = counters_collection.find_one_and_update(
        {"_id": "receipt_number"},
        {"$inc": {"seq": 1}},
        upsert=True,
        return_document=ReturnDocument.AFTER
    )
    return f"REC-{c['seq']:05d}"


def fee(s, m):
    return round(sum(monthly_heads(s, m).values()), 2)


def monthly_heads(s, m):
    return {
        "admission_fee": money(s.get("admission_fee")) if m == "April" else 0,
        "annual_fee": money(s.get("annual_fee")) if m == "April" else 0,
        "tuition_fee": money(s.get("tuition_fee")),
        "transport_fee": transport_due(s, m),
        "devl_fee": round(money(s.get("devl_fee")) / 12, 2),
        "eclass": round(money(s.get("eclass")) / 12, 2),
        "science": round(money(s.get("science")) / 12, 2),
        "computer": round(money(s.get("computer")) / 12, 2),
        "kgarten": round(money(s.get("kgarten")) / 12, 2)
    }


def tx_months(t):
    md = t.get("month_details")
    if isinstance(md, dict) and md:
        return list(md)

    m = t.get("months") or t.get("selected_months") or t.get("month") or t.get("selected_month")
    return m if isinstance(m, list) else [x.strip() for x in m.split(",") if x.strip()] if isinstance(m,str) else []


def tx_paid(t, m=None):
    md = t.get("month_details")

    if m and isinstance(md, dict) and m in md:
        d = md[m] or {}
        return money(d.get("paid", d.get("fee_paid", d.get("paid_amount", d.get("amount_paid", 0)))))

    if "fee_paid" in t:
        return money(t.get("fee_paid"))

    return money(t.get("paid_amount", t.get("paid", t.get("amount_paid", 0))))


def active_transactions(adm):
    return [t for t in tran_col.find({"adm_code": adm}).sort([("date", 1), ("_id", 1)])
            if not t.get("is_cancelled") and str(t.get("status", "")).strip().lower()
            not in ("cancelled", "canceled", "void", "reversed")]


def month_paid(adm, m):
    student = active_student(adm) or {}
    paid = dict.fromkeys(MONTHS, 0.0)
    for t in active_transactions(adm):
        md = t.get("month_details")
        if isinstance(md, dict) and md:
            for month in MONTHS:
                if month in md:
                    paid[month] = round(paid[month] + tx_paid(t, month), 2)
            continue
        remaining = tx_paid(t)
        for month in MONTHS:
            if month not in tx_months(t):
                continue
            part = min(remaining, max(fee(student, month) - paid[month], 0))
            paid[month] = round(paid[month] + part, 2)
            remaining = round(remaining - part, 2)
            if remaining <= 0:
                break
    return paid[m]


def month_head_paid(adm, m):
    student = active_student(adm) or {}
    remaining = min(month_paid(adm, m), fee(student, m))
    totals = monthly_heads(student, m)
    paid = {}
    for key in HEADS:
        paid[key] = round(min(remaining, totals[key]), 2)
        remaining = round(remaining - paid[key], 2)
    return paid


def month_balance(adm, m):
    result = None

    for t in tran_col.find({"adm_code": adm}).sort("date", 1):
        md = t.get("month_details")

        if isinstance(md, dict) and m in md:
            d = md[m] or {}
            if isinstance(d, dict) and "balance" in d:
                result = money(d["balance"])
        elif m in tx_months(t):
            if "balance_amount" in t:
                result = money(t["balance_amount"])
            elif "balance" in t:
                result = money(t["balance"])

    return result


def balance(s, adm, m):
    return round(max(fee(s, m) - month_paid(adm, m), 0), 2)


def month_late_fee_paid(adm, m):
    total = 0

    for t in active_transactions(adm):
        d = (t.get("month_details") or {}).get(m, {})

        if isinstance(d, dict):
            total += money(d.get("late_fee_paid", 0))
        elif m in tx_months(t):
            total += money(t.get("late_fee_paid", t.get("late_fee", 0)))

    return round(total, 2)


def month_late_fee_assessed(adm, m):
    assessed = 0

    for t in active_transactions(adm):
        d = (t.get("month_details") or {}).get(m, {})

        if isinstance(d, dict):
            assessed = max(assessed, money(
                d.get("late_fee_assessed", d.get("late_fee", 0))))

    return assessed


def month_late_fee(s, adm, m, today=None):
    today = today or datetime.now(IST).date()
    base_balance = balance(s, adm, m)
    assessed = month_late_fee_assessed(adm, m)

    year = today.year if today.month >= 4 else today.year - 1
    month_number = MONTHS.index(m) + 4
    if month_number > 12:
        month_number -= 12

    due = date(year if MONTHS.index(m) <
               9 else year + 1, month_number, DUE_DAY)

    if base_balance > 0 and today > due:
        assessed = max(assessed, (today - due).days * LATE_FEE_PER_DAY)

    return round(max(assessed - month_late_fee_paid(adm, m), 0), 2)


def paid_status(s, adm, m):
    return balance(s, adm, m) <= 0 and month_late_fee(s, adm, m) <= 0


def first_due_month(s, adm):
    return next((m for m in MONTHS if not paid_status(s, adm, m)), "April")


def payable(s, adm, m):
    i = MONTHS.index(m)
    return round(sum(
        balance(s, adm, x) + month_late_fee(s, adm, x)
        for x in MONTHS[:i + 1]
    ), 2)


def outstanding(s, adm):
    return round(sum(
        balance(s, adm, m) + month_late_fee(s, adm, m)
        for m in MONTHS
    ), 2)


def history(adm):
    rows = []

    for x in reversed(active_transactions(adm)):
        x["month"] = ", ".join(tx_months(x))
        rows.append(SimpleNamespace(**x))

    return rows


# ---------------- PARENT LOGIN API ----------------

@app.route("/api/login", methods=["POST"])
def api_login():
    try:
        d=request_data()
        adm=str(d.get("adm_code","")).strip().upper()
        pwd=str(d.get("password","")).strip()
        if not adm or len(adm)>128 or not pwd or len(pwd)>512:
            return jsonify(success=False,message="Admission Code and Password required"),400
        attempt=login_attempt(master_col.database,adm)
        s=active_student(adm)
        if not verify_password(s,pwd):
            return jsonify(success=False,message="Invalid Admission Code or Password"),401
        login_success(master_col.database,attempt)
        sc=school(s)
        return jsonify(success=True,academic_session=s["academic_session"],token=issue_token(s),adm_code=adm,
            student_name=s.get("student_name",""),**{"class":s.get("class","")},section=s.get("sec",s.get("section","")),
            father_name=s.get("father_name",""),photo=photo_marker(s),school_name=sc.get("name",""),
            school_address=sc.get("address",""),school_phone=sc.get("phone",""),school_email=sc.get("email","")),200
    except (HTTPException,PyMongoError):raise
    except Exception:
        app.logger.exception("Parent API login failed")
        return jsonify(success=False,message="Unable to process login"),500


@app.route("/api/parent/photo", methods=["GET"])
def parent_photo_api():
    student=active_parent()
    if not student:return jsonify(success=False),401
    return photo_response(master_col.database,student)


# ---------------- PARENT ATTENDANCE API ----------------

@app.route("/api/parent/attendance", methods=["GET"])
def parent_attendance_api():
    try:
        student=active_parent()
        if not student:return jsonify(success=False,message="Invalid or expired login. Please login again."),401
        adm=student["adm_code"]

        records = list(
            attendance_collection.find(
                {**session_scope(student), "academic_session":student["academic_session"]},
                {
                    "_id": 0,
                    "date": 1,
                    "status": 1
                }
            ).sort("date", 1)
        )

        attendance = []

        for item in records:
            attendance.append({
                "date": str(item.get("date", "")),
                "status": str(item.get("status", "")).strip().upper()
            })

        return jsonify({
            "success": True,
            "student": {
                "adm_code": adm,
                "student_name": student.get("student_name", ""),
                "class": student.get("class", ""),
                "section": student.get("sec", student.get("section", "")),
                "photo": photo_marker(student)
            },
            "academic_session":student["academic_session"],
            "attendance": attendance
        }), 200

    except PyMongoError:raise
    except Exception:
        app.logger.exception("Parent attendance API failed")
        return jsonify(
            success=False,
            message="Unable to load attendance"
        ), 500


# ---------------- PARENT REPORT CARD API ----------------

@app.route("/api/parent/report-card", methods=["GET"])
def parent_report_card_api():
    try:
        student=active_parent()
        if not student:return jsonify(success=False,message="Invalid or expired login. Please login again."),401
        adm=student["adm_code"]

        mc = master_col.database["marks"]

        exam_docs = list(mc.find({**session_scope(student), "academic_session":student["academic_session"]}))

        exams = sorted(set(
            str(x.get("exam", "")).strip()
            for x in exam_docs if x.get("exam")
        ))

        exam = request.args.get("exam", "").strip()

        if not exam or exam not in exams:
            exam = exams[0] if exams else ""

        school_id = student["school_id"]

        marks = list(mc.find({
            "adm_code": adm,
            "exam": exam,
            "academic_session":student["academic_session"],
            "school_id": school_id
        }).sort("subject", 1)) if exam else []

        import math
        def valid_number(value):
            try:return value is not None and math.isfinite(float(value)) and float(value)>=0
            except (TypeError,ValueError):return False
        def num(value):
            return float(value) if valid_number(value) else 0.0

        expected=expected_subjects(master_col.database,{"school_id":school_id,"academic_session":student["academic_session"]},student.get("class"))
        total,maximum,percentage,grade,result=calculate(marks,expected)

        subject_data = [{
            "subject": str(x.get("subject", "")),
            "marks": num(x.get("marks")),
            "max_marks": num(x.get("max_marks"))
        } for x in marks]

        return jsonify({
            "success": True,
            "student": {
                "adm_code": adm,
                "student_name": student.get("student_name", ""),
                "class": student.get("class", ""),
                "section": student.get("sec", student.get("section", "")),
                "father_name": student.get("father_name", "")
            },
            "academic_session":student["academic_session"],
            "exams": exams,
            "exam": exam,
            "marks": subject_data,
            "total": round(total, 2),
            "maximum": round(maximum, 2),
            "percentage": percentage,
            "grade": grade,
            "result": result
        }), 200

    except PyMongoError:raise
    except Exception:
        app.logger.exception("Parent report card API failed")
        return jsonify(success=False, message="Unable to load report card"), 500


# ---------------- WEB LOGIN ----------------

@app.route("/", methods=["GET", "POST"])
def login():
    if request.method=="POST":
        check_login_csrf()
        adm=request.form.get("adm_code","").strip().upper()
        pwd=request.form.get("password","")
        if adm and len(adm)<=128 and pwd and len(pwd)<=512:
            attempt=login_attempt(master_col.database,adm)
            student=active_student(adm)
            if verify_password(student,pwd):
                login_success(master_col.database,attempt)
                start_web_session(student)
                return redirect(url_for("dashboard"))
        flash("Invalid login credentials","error")
    return render_template("parent_login.html",school=school())



# Session ledger: amounts in paise, identical to Admin Fee Entry.
def cents(v):
    n=Decimal(str(v or 0))
    if not n.is_finite() or n<0 or n>100000000: raise ValueError("Invalid amount")
    return int((n*100).quantize(Decimal("1"),rounding=ROUND_HALF_UP))
def gross_rows(s):
    rows={}
    for m in MONTHS:
        rows[m]={k:int((Decimal(cents(h["amount"]))*Decimal(str(h["month_percent"].get(m,0)))/100).quantize(Decimal("1"),rounding=ROUND_HALF_UP)) for k,h in s["fee_heads"].items()}
    override=s.get("transport_monthly_due")
    if override is not None:
        for m in MONTHS:
            rows[m]["transport_fee"]=cents(override[m])
    return rows

def ledger(s):
    rows=gross_rows(s)
    discount=cents(s.get("discount"))
    gross=sum(sum(r.values()) for r in rows.values())
    if discount>gross: raise ValueError("Discount exceeds gross fee")
    # Allocate annual discount in chronological order, tuition first within each month.
    for r in rows.values():
        for k in sorted(r,key=lambda k:k!="tuition_fee"):
            d=min(discount,r[k]);r[k]-=d;discount-=d
    if sum(sum(r.values()) for r in rows.values())!=cents(s["total_fee"]): raise ValueError("Fee snapshot mismatch; review admission fee configuration")
    rows={"Previous Pending":{"previous_pending":cents(s.get("previous_pending_fee"))}, **rows}
    for t in s.get("fee_payments",[]):
        if t.get("is_cancelled"): continue
        for m,heads in t["allocation"].items():
            for k,v in heads.items():
                rows[m][k]-=v
                if rows[m][k]<0: raise ValueError("Payment ledger mismatch")
    return rows
def selection_breakdown(rows, requested):
    chosen=set(requested)
    indices=[i for i,m in enumerate(MONTHS) if m in chosen]
    earlier=set(MONTHS[:max(indices)])-chosen if indices else set()
    selected=[m for m in rows if (m in chosen or m in earlier or (indices and m=="Previous Pending")) and sum(rows[m].values())>0]
    parts={"session":0,"previous":0,"selected":0}
    for m in selected:
        key="session" if m=="Previous Pending" else "previous" if m in earlier else "selected"
        parts[key]+=sum(rows[m].values())
    return selected,parts


def session_scope(student):
    return {"adm_code": student["adm_code"], "school_id": student.get("school_id") or "SCHOOL001"}


def display_date(value):
    if isinstance(value,datetime):return value.strftime("%d-%m-%Y %I:%M:%S %p")
    return str(value) if value else "-"

def session_view(student, record):
    try:
        rows = ledger(record)
    except (ValueError, KeyError, ArithmeticError, TypeError):
        app.logger.exception("Session ledger invalid")
        return "Fee ledger unavailable. Please contact school.", 409
    names = {k: h.get("name", k) for k,h in record["fee_heads"].items()}
    names["previous_pending"] = "Previous Session Dues"
    history = []
    for t in reversed(record.get("fee_payments", [])):
        if t.get("is_cancelled") or str(t.get("status", "")).lower() in ("cancelled", "canceled", "void", "reversed"):
            continue
        history.append(dict(receipt=t.get("receipt_no", ""), date=display_date(t.get("date")), months=", ".join(t.get("months", [])), paid=t.get("paid",0)/100, fine=t.get("late",0)/100, allocation=head_history(t)))
    session.setdefault("payment_csrf", secrets.token_urlsafe(32))
    # Store large head selections server-side, not in the signed session cookie.
    mobile_selection=None
    handoff_key=session.pop("mobile_selection_key",None)
    if handoff_key:
        item=master_col.database.mobile_checkout_tickets.find_one_and_delete({
            "_id":handoff_key,"purpose":"dashboard_selection","school_id":record["school_id"],
            "adm_code":record["adm_code"],"academic_session":record["academic_session"],
            "student_id":record["_id"],"expires_at":{"$gt":datetime.now(timezone.utc)}})
        if item:mobile_selection=item.get("selection")
    if mobile_selection is None:
        mobile_selection={"months":session.pop("mobile_months", [])}
    if mobile_selection.get("collection_type")=="head" and (mobile_selection.get("academic_session")!=record["academic_session"] or mobile_selection.get("fee_version")!=record.get("fee_version",0)):
        mobile_selection={}
    return render_template("session_dashboard.html", mobile_selection=mobile_selection, fee_version=record.get("fee_version",0), payment_csrf=session["payment_csrf"], payment_enabled=bool(rz), upi_enabled=bool(upi_config(record)), student={**student, **{k:record[k] for k in ("class","sec","student_name") if k in record}}, school=school(record), selected=record["academic_session"], rows=rows, names=names, history=history, status=record.get("status",""), total=sum(sum(r.values()) for r in rows.values())/100)

@app.route("/student-photo")
def web_student_photo():
    student=web_parent()
    if not student:abort(401)
    return photo_response(master_col.database,student)


# ---------------- DASHBOARD ----------------

@app.route("/dashboard")
def dashboard():
    record=web_parent()
    if not record:
        flash("Please login again","error")
        return redirect(url_for("login"))
    scope={**session_scope(record),"academic_session":record["academic_session"],"status":"Active"}
    record=recover_for_view(scope,record)
    session["fee_session"]=record["academic_session"]
    return session_view(record,record)


def payment_context():
    student=web_parent()
    if not student:abort(401)
    if session.get("fee_session")!=student["academic_session"]:abort(409)
    expected=session.get("payment_csrf","")
    supplied=request.headers.get("X-CSRF-Token","")
    if not expected or not supplied or not supplied.isascii() or not secrets.compare_digest(expected,supplied):abort(403)
    scope={**session_scope(student),"academic_session":student["academic_session"],"status":"Active"}
    return scope,student

def payment_quote(record, months=None, *, selection=None):
    """Quote exact outstanding allocations in integer paise.
    Old month-list callers remain supported; head selection is explicit and
    bound to the student's current academic session and ledger version.
    """
    data = selection if selection is not None else {"months": months}
    if not isinstance(data, dict):
        raise ValueError("Invalid payment selection")
    kind = data.get("collection_type", "month")
    rows = ledger(record)
    if kind == "head":
        if data.get("academic_session") != record["academic_session"] or type(data.get("fee_version")) is not int or data["fee_version"] != record.get("fee_version", 0):
            raise ValueError("Fee ledger changed. Refresh fees and select again.")
        requested = data.get("head_amounts")
        if not isinstance(requested, dict) or not requested or data.get("months"):
            raise ValueError("Select at least one fee head")
        for month, heads in requested.items():
            if month not in rows or not isinstance(heads, dict) or not heads:
                raise ValueError("Invalid fee period")
            for head, value in heads.items():
                if type(value) is not int or value <= 0 or value > rows[month].get(head, 0):
                    raise ValueError("Fee head amount exceeds outstanding or is invalid. Refresh fees.")
        allocation = {m: {k: requested[m][k] for k in row if k in requested[m]}
                      for m, row in rows.items() if m in requested}
        selected = list(allocation)
        parts = {"session": 0, "previous": 0, "selected": 0}
        for m, heads in allocation.items():
            parts["session" if m == "Previous Pending" else "selected"] += sum(heads.values())
    elif kind == "month":
        if "head_amounts" in data:
            raise ValueError("Select Head Wise payment for individual amounts")
        months = data.get("months")
        if not isinstance(months, list) or not months or any(m not in [*MONTHS,"Previous Pending"] for m in months):
            raise ValueError("Select valid months")
        selected, parts = selection_breakdown(rows, months)
        allocation = {m: {k:v for k,v in rows[m].items() if v} for m in selected}
    else:
        raise ValueError("Invalid payment selection")
    due = sum(parts.values())
    late = sum(max(0, (datetime.now(IST).date()-date(int(record["academic_session"].split("-")[0])+(MONTHS.index(m)>=9),(MONTHS.index(m)+3)%12+1,10)).days)*500 for m in selected if m in MONTHS)
    if due <= 0: raise ValueError("No outstanding fee")
    return rows, selected, parts, allocation, due, late

def payment_selection(data):
    """Keep only the quoted selection (not client payment details)."""
    if data.get("collection_type") == "head":
        return {k: data[k] for k in ("collection_type", "head_amounts", "academic_session", "fee_version")}
    return {"months": data.get("months")}

def check_reviewed_amount(data, total, *, required=False):
    if required or "amount" in data:
        if type(data.get("amount")) is not int or data["amount"] != total:
            raise ValueError("Fee amount changed. Refresh fees and review the amount again.")

def head_history(t):
    allocation=t.get("allocation")
    labels=t.get("labels")
    if not isinstance(allocation,dict):return {}
    if not isinstance(labels,dict):labels={}
    return {m: {k: {"label": labels.get(k, "Previous Session Dues" if k == "previous_pending" else k), "paid": v}
                for k,v in heads.items() if type(v) is int and v>0}
            for m,heads in allocation.items() if isinstance(heads,dict) and heads}

def ledger_summary(record, rows):
    paid = {}
    for t in record.get("fee_payments", []):
        if t.get("is_cancelled") or str(t.get("status","")).lower() in ("cancelled","canceled","void","reversed"):
            continue
        for m,heads in (t.get("allocation") or {}).items():
            for k,v in heads.items():
                paid.setdefault(m,{})[k] = paid.get(m,{}).get(k,0) + v
    return [{"month":m, "heads":{k:{"paid":paid.get(m,{}).get(k,0),"outstanding":v,
              "original":v+paid.get(m,{}).get(k,0)} for k,v in row.items()},
              "outstanding":sum(row.values())} for m,row in rows.items()]

def pending_upi_blocks(record, rows, allocation):
    """Keep bank verification open, but block only overlapping unpaid fee heads.

    A pending reference is not proof of payment. If its fee allocation has
    already been cleared, retain it for bank reconciliation rather than posting
    it again or blocking unrelated future fees.
    """
    orders = master_col.database.direct_upi_requests
    owner = {k: record[k] for k in ("school_id", "academic_session", "adm_code")}
    owner["student_id"] = record["_id"]
    for item in orders.find({**owner, "status": {"$in": ["pending", "needs_review"]}}):
        old = item.get("allocation")
        # Unknown legacy allocation: fail closed instead of risking a second payment.
        if not isinstance(old, dict) or not old:
            return True
        outstanding = []
        for month, heads in old.items():
            if month not in rows or not isinstance(heads, dict) or not heads:
                return True
            for head, amount in heads.items():
                if head not in rows[month] or type(amount) is not int or amount < 0:
                    return True
                if amount > 0 and rows[month][head] > 0:
                    outstanding.append((month, head))
        if not outstanding:
            # Keep the original status/UTR and admin verification workflow intact.
            # This flag means possible duplicate or changed fee allocation, not
            # confirmed bank credit. Never generate a receipt or refund here.
            orders.update_one(
                {"_id": item["_id"], **owner,
                 "status": {"$in": ["pending", "needs_review"]}},
                {"$set": {"reconciliation_required": True,
                          "reconciliation_reason": "fee_allocation_already_cleared",
                          "possible_duplicate_payment": True}}
            )
            continue
        if any(allocation.get(month, {}).get(head, 0) > 0
               for month, head in outstanding):
            return True
    return False


def order_owner(scope,record):
    return {**{k:v for k,v in scope.items() if k!="status"},"student_id":record["_id"]}

def allocation_overlap(a,b):
    if not isinstance(a,dict) or not isinstance(b,dict):return True
    return any(amount>0 and b.get(m,{}).get(k,0)>0 for m,heads in a.items() for k,amount in heads.items())

def remote_order_state(order):
    """Never trust checkout fields for money or status; fetch from provider."""
    remote=rz.order.fetch(order["_id"])
    if remote.get("amount")!=order["amount"] or remote.get("currency")!="INR":return "review",None
    attempts=remote.get("attempts",0)
    if not isinstance(attempts,int) or attempts<0:return "review",None
    if attempts==0 and remote.get("status")=="created":return "unused",None
    result=rz.order.payments(order["_id"])
    items=result.get("items",[])
    if not isinstance(items,list) or len(items)!=attempts or result.get("count")!=len(items):return "review",None
    captured=[x for x in items if x.get("status")=="captured"]
    if len(captured)==1 and all(x.get("status") in ("failed","captured") for x in items):
        payment=rz.payment.fetch(captured[0]["id"])
        if payment_matches(order,payment) and payment["id"]==captured[0]["id"]:return "captured",payment["id"]
        return "review",None
    if remote.get("status") in ("created","attempted") and items and all(x.get("status")=="failed" for x in items):return "failed",None
    return "review",None

def payment_matches(order,payment):
    return payment.get("order_id")==order["_id"] and payment.get("amount")==order["amount"] and payment.get("currency")=="INR" and payment.get("status")=="captured" and payment.get("amount_refunded",0)==0 and isinstance(payment.get("id"),str)

def recover_for_view(scope,record):
    """Best-effort recovery on web dashboard / native fee refresh.
    The signed webhook is the primary asynchronous recovery mechanism.
    A provider outage must not prevent read-only fee viewing.
    """
    if not rz:return record
    db=master_col.database;orders=db.parent_payment_orders
    try:
        now=datetime.now(timezone.utc)
        query={**order_owner(scope,record),"status":{"$in":["created","superseded"]},
               "$or":[{"next_check_at":{"$exists":False}},{"next_check_at":{"$lte":now}}]}
        for order in orders.find(query).sort("created_at",-1).limit(8):
            claim=orders.update_one({"_id":order["_id"],"status":{"$in":["created","superseded"]},"$or":[{"next_check_at":{"$exists":False}},{"next_check_at":{"$lte":now}}]},
                    {"$set":{"next_check_at":now+timedelta(minutes=2)}})
            if not claim.modified_count:continue
            try:
                state,pid=remote_order_state(order)
                if state=="captured":post_captured_payment(scope,order,pid)
            except Exception:app.logger.warning("Payment recovery check deferred")
        return db.student_sessions.find_one({**scope,"_id":record["_id"]}) or record
    except Exception:
        app.logger.warning("Payment recovery unavailable; showing stored ledger")
        return record

def recent_upi_overlap(record,allocation):
    now=datetime.now(timezone.utc)
    owner=order_owner({**session_scope(record),"academic_session":record["academic_session"]},record)
    for quote in master_col.database.direct_upi_requests.find({**owner,"status":"quoted","created_at":{"$gte":now-timedelta(minutes=15)}}):
        if allocation_overlap(quote.get("allocation"),allocation):return True
    return False

def check_existing_orders(scope,record,allocation=None,amount=None,parts=None):
    """Return reusable order or an error; verify outstanding provider attempts
    even if a different checkout method is selected. Failed/unused orders
    with a different quote can be superseded, never treated as paid."""
    orders=master_col.database.parent_payment_orders
    owner=order_owner(scope,record)
    if orders.find_one({**owner,"status":"needs_review"}):
        return None,"Previous payment needs review. Contact school before paying again."
    reusable=None
    recent=datetime.now(timezone.utc)-timedelta(days=1)
    for pending in orders.find({**owner,"$or":[{"status":"created"},{"status":"superseded","superseded_at":{"$gte":recent}}]}):
        state,pid=remote_order_state(pending)
        if state=="captured":
            result=app.make_response(post_captured_payment(scope,pending,pid))
            if result.status_code==200:return None,"Earlier payment verified and posted. Refresh fees before paying again."
            return None,"Earlier payment needs reconciliation. Do not pay again."
        if state=="review" or pending.get("reconciliation_outcome")=="retry_requested":return None,"Earlier payment is still unconfirmed. Try again later; do not pay twice."
        if pending.get("status")=="superseded":continue
        if allocation is not None and pending.get("amount")==amount and pending.get("allocation")==allocation and pending.get("parts")==parts and reusable is None:
            reusable=pending
        elif allocation is None:
            # For a UPI quote, do not discard an unpaid Razorpay order until
            # the provider shows failed attempts or the quote has aged.
            created=pending.get("created_at")
            if state=="unused" and isinstance(created,datetime):
                if created.tzinfo is None:created=created.replace(tzinfo=timezone.utc)
                if created>datetime.now(timezone.utc)-timedelta(minutes=15):
                    return None,"Recent online checkout exists. If not paid, retry UPI after 15 minutes; if debited, contact school."
            orders.update_one({"_id":pending["_id"],"status":"created"},{"$set":{"status":"superseded","superseded_at":datetime.now(timezone.utc)}})
        else:
            orders.update_one({"_id":pending["_id"],"status":"created"},{"$set":{"status":"superseded","superseded_at":datetime.now(timezone.utc)}})
    return reusable,None

@app.route("/create_order", methods=["POST"])
def create_order():
    scope, record = payment_context()
    return create_order_core(scope, record)

def create_order_core(scope,record):
    if not rz:return jsonify(error="Razorpay not configured"),503
    if not record:return jsonify(error="Student session missing"),404
    db=master_col.database
    try:
        with payment_lock(db,record):
            record=db.student_sessions.find_one({**scope,"_id":record["_id"]})
            if not record:return jsonify(error="Student session missing"),404
            data=request_data()
            rows,selected,parts,allocation,due,late=payment_quote(record,selection=data)
            # Native application already supplies the reviewed total.
            check_reviewed_amount(data,due+late,required=request.path=="/api/parent/native-order")
            reusable,error=check_existing_orders(scope,record,allocation,due+late,parts)
            if error:return jsonify(error=error),409
            if pending_upi_blocks(record,rows,allocation):
                return jsonify(error="Selected fees have a UPI payment awaiting verification. Contact school; do not pay again."),409
            if recent_upi_overlap(record,allocation):
                return jsonify(error="Recent UPI QR exists. Submit UTR if paid. If unpaid, retry online after 15 minutes."),409
            if reusable:return jsonify(order_id=reusable["_id"],key=KEY,amount=due+late,parts=parts,late=late)
            order=rz.order.create({"amount":due+late,"currency":"INR","receipt":secrets.token_hex(16),"notes":{"adm_code":scope["adm_code"],"school_id":scope["school_id"],"academic_session":scope["academic_session"]}})
            if not isinstance(order.get("id"),str) or order.get("amount")!=due+late or order.get("currency")!="INR":
                return jsonify(error="Unable to confirm payment order. Contact school."),409
            db.parent_payment_orders.insert_one({"_id":order["id"],**order_owner(scope,record),"months":selected,"parts":parts,"allocation":allocation,"collection_type":data.get("collection_type","month"),"due":due,"late":late,"amount":due+late,"status":"created","created_at":datetime.now(timezone.utc)})
            return jsonify(order_id=order["id"],key=KEY,amount=due+late,parts=parts,late=late)
    except PaymentBusy as e:return jsonify(error=str(e)),409
    except ValueError as e:return jsonify(error=str(e)),409
    except HTTPException:raise
    except Exception:
        app.logger.exception("Order creation failed")
        return jsonify(error="Unable to create payment order. Reload and try again."),409

@app.route("/verify_payment", methods=["POST"])
def verify_payment():
    scope, record = payment_context()
    return verify_payment_core(scope, record)

def verify_payment_core(scope, record):
    order_scope = {k: v for k, v in scope.items() if k != "status"}
    if not rz or not record: return jsonify(error="Payment unavailable"), 503
    data=request_data()
    orders=master_col.database.parent_payment_orders
    col=master_col.database.student_sessions
    oid=data.get("razorpay_order_id", "")
    pid=data.get("razorpay_payment_id", "")
    if not isinstance(oid,str) or not oid.startswith("order_") or not isinstance(pid,str) or not pid.startswith("pay_"):
        return jsonify(error="Invalid payment reference. Contact school."),400
    order=orders.find_one({"_id":oid, **order_scope, "student_id":record["_id"]})
    if not order:
        app.logger.warning("Payment order missing: %s; database=%s",oid,orders.database.name)
        return jsonify(error="Order record missing. School must reconcile this payment."),409
    if any(order.get(k)!=v for k,v in order_scope.items()) or order.get("student_id")!=record["_id"]:
        app.logger.warning("Payment order ownership or session mismatch: %s",oid)
        return jsonify(error="Order session mismatch. School must reconcile this payment."),409
    try:
        rz.utility.verify_payment_signature({"razorpay_order_id":order["_id"],"razorpay_payment_id":pid,"razorpay_signature":data.get("razorpay_signature", "")})
        payment=rz.payment.fetch(pid)
        if not payment_matches(order,payment) or payment["id"]!=pid:
            return jsonify(error="Payment not confirmed as captured. Contact school before retrying."),409
    except Exception:
        app.logger.exception("Payment verification failed")
        return jsonify(error="Unable to verify payment. Contact school with payment reference."),400
    return post_captured_payment(scope, order, pid)


def flag_cleared_upi_after_razorpay(scope, order):
    try:
        record = master_col.database.student_sessions.find_one(
            {**scope, "_id": order["student_id"]}
        )
        if record:
            pending_upi_blocks(record, ledger(record), {})
    except Exception:
        app.logger.exception("Unable to flag UPI reconciliation after Razorpay posting")


def post_captured_payment(scope, order, pid):
    # School manual collection, UPI approval and Parent capture/recovery all
    # serialize against the same student/session lease. When a capture is
    # recovered during create_order_core, its caller already holds the lease.
    db=master_col.database
    lock_record={'school_id':order['school_id'],'academic_session':order['academic_session'],'_id':order['student_id']}
    try:
        if held_payment_lock(db,lock_record):
            return post_captured_locked(scope,order,pid)
        with payment_lock(db,lock_record):
            return post_captured_locked(scope,order,pid)
    except PaymentBusy as exc:
        return jsonify(error=str(exc)),409

def post_captured_locked(scope, order, pid):
    orders=master_col.database.parent_payment_orders
    col=master_col.database.student_sessions
    current=orders.find_one({"_id":order["_id"]})
    if not current or current.get("student_id")!=order.get("student_id"):
        return jsonify(error="Order not available for verification"),409
    order=current
    if order.get("status")=="reconciled":
        # A late capture contradicts a prior no-debit/refund decision.
        # Reopen for manual review, NEVER silently create another receipt.
        orders.update_one({"_id":order["_id"],"status":"reconciled"},{"$set":{"status":"needs_review","payment_id":pid,"reconciliation_reason":"capture_after_operator_reconciliation"}})
        return jsonify(error="Payment arrived after reconciliation. Contact school; do not pay again."),409
    if order.get("status")=="needs_review" and order.get("reconciliation_reason")=="capture_after_operator_reconciliation":
        return jsonify(error="Late capture requires operator review. Do not pay again."),409
    if order.get("status")=="posted" and order.get("reconciliation_outcome")=="receipt_recorded":
        record=col.find_one({**scope,"_id":order["student_id"]})
        match=next((t for t in (record or {}).get("fee_payments",[]) if t.get("receipt_no")==order.get("receipt_no") and not t.get("is_cancelled") and (t.get("payment_details") or {}).get("payment_reference")==pid and t.get("paid",0)+t.get("late",0)==order.get("amount")),None)
        if match:return jsonify(status="success",receipt_no=match["receipt_no"])
        orders.update_one({"_id":order["_id"]},{"$set":{"status":"needs_review","reconciliation_reason":"reconciled_receipt_unavailable"}})
        return jsonify(error="Reconciled receipt needs review. Do not pay again."),409
    token="razorpay:"+order["_id"]
    orders.update_one({"_id":order["_id"]},{"$set":{"payment_id":pid}})
    try:
        # Check the stored quote itself before reducing any ledger amount.
        # Old invalid snapshots stay available for reconciliation.
        allocation=order.get("allocation")
        due=order.get("due");late=order.get("late");amount=order.get("amount")
        if not isinstance(allocation,dict) or not allocation or any(m not in [*MONTHS,"Previous Pending"] or not isinstance(heads,dict) or not heads or any(type(v) is not int or v<=0 for v in heads.values()) for m,heads in allocation.items()) or any(type(v) is not int or v<0 for v in (due,late,amount)) or due<=0 or sum(v for heads in allocation.values() for v in heads.values())!=due or due+late!=amount:
            raise ValueError("Invalid captured-order snapshot")
        for attempt in range(4):
            record=col.find_one({**scope,"_id":order["student_id"]})
            if not record:break
            for t in record.get("fee_payments",[]):
                if t.get("token")==token:
                    if t.get("is_cancelled"):
                        orders.update_one({"_id":order["_id"]},{"$set":{"status":"needs_review","reconciliation_reason":"existing_receipt_cancelled"}})
                        return jsonify(error="Original receipt was cancelled. Contact school; do not pay again."),409
                    orders.update_one({"_id":order["_id"]},{"$set":{"status":"posted","receipt_no":t["receipt_no"]}})
                    flag_cleared_upi_after_razorpay(scope, order)
                    return jsonify(status="success",receipt_no=t["receipt_no"])
            rows=ledger(record)
            if any(rows.get(m,{}).get(k,0)<v for m,heads in order["allocation"].items() for k,v in heads.items()): break
            heads={}
            for values in order["allocation"].values():
                for k,v in values.items(): heads[k]=heads.get(k,0)+v
            payment_now=datetime.now(IST)
            t={"token":token,**allocate_wing_receipt(master_col.database,record,receipt),"adm_code":scope["adm_code"],"student_name":record["student_name"],"class":record["class"],"section":record["sec"],"months":order["months"],"due_breakdown":order["parts"],"payment_details":{"payment_reference":pid,"razorpay_order_id":order["_id"]},"allocation":order["allocation"],"heads":heads,"labels":{**{k:h.get("name",k) for k,h in record["fee_heads"].items()},"previous_pending":"Previous Session Dues"},"paid":order["due"],"late":order["late"],"due":order["due"],"date":payment_now.replace(tzinfo=None),"date_utc":payment_now.astimezone(timezone.utc),"date_ist":payment_now.isoformat(timespec="seconds"),"mode":"Online","remark":"Parent Razorpay payment","collected_by":"Parent Portal","is_cancelled":False}
            newbal=sum(sum(r.values()) for r in rows.values())-order["due"]
            if order.get("collection_type")=="head":
                t["collection_type"]="head"
                t["student_balance_after"]=newbal
            filt={**scope,"_id":record["_id"],"fee_payments.token":{"$ne":token},"fee_version":record["fee_version"] if "fee_version" in record else {"$exists":False}}
            res=col.update_one(filt,{"$push":{"fee_payments":t},"$inc":{"fee_version":1},"$set":{"balance_fee":newbal/100,"paid_fee":(cents(record["total_fee"])+cents(record.get("previous_pending_fee"))-newbal)/100}})
            if res.modified_count:
                orders.update_one({"_id":order["_id"]},{"$set":{"status":"posted","receipt_no":t["receipt_no"]}})
                flag_cleared_upi_after_razorpay(scope, order)
                return jsonify(status="success",receipt_no=t["receipt_no"])
    except Exception:
        app.logger.exception("Captured payment posting failed")
    orders.update_one({"_id":order["_id"],"status":{"$ne":"posted"}},{"$set":{"status":"needs_review"}})
    return jsonify(error="Payment captured but ledger needs review. Do not pay again. Contact school: "+pid),409

@app.post("/razorpay/webhook")
def razorpay_webhook():
    if not WEBHOOK_SECRET or not rz:return jsonify(error="Webhook not configured"),503
    raw=request.get_data(cache=True)
    supplied=request.headers.get("X-Razorpay-Signature","")
    if not supplied or len(supplied)!=64 or not supplied.isascii():return jsonify(error="Invalid signature"),400
    expected=hmac.new(WEBHOOK_SECRET.encode(),raw,hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected,supplied):return jsonify(error="Invalid signature"),400
    event=request.get_json(silent=True)
    if not isinstance(event,dict):return jsonify(error="Invalid event"),400
    if event.get("event") not in ("payment.captured","order.paid"):return jsonify(status="ignored"),200
    payload=event.get("payload",{})
    if not isinstance(payload,dict):return jsonify(error="Invalid payload"),400
    obj=payload.get("payment",{})
    entity=obj.get("entity",{}) if isinstance(obj,dict) else {}
    if not isinstance(entity,dict):return jsonify(error="Invalid payment"),400
    oid=entity.get("order_id");pid=entity.get("id")
    if not isinstance(oid,str) or not oid.startswith("order_") or not isinstance(pid,str) or not pid.startswith("pay_"):
        return jsonify(error="Invalid payment reference"),400
    db=master_col.database;orders=db.parent_payment_orders
    order=orders.find_one({"_id":oid})
    if not order:
        # Do not post an unknown payment. Return a retryable error for
        # temporarily missing orders (or operator reconciliation).
        app.logger.warning("Webhook order is not linked to a local payment")
        return jsonify(error="Order not found; retry or reconcile"),503
    try:
        payment=rz.payment.fetch(pid)
        if order.get("status")=="reconciled" and order.get("reconciliation_outcome")=="refunded" and payment.get("id")==pid and payment.get("order_id")==oid and payment.get("amount")==order.get("amount") and payment.get("currency")=="INR" and payment.get("amount_refunded")==order.get("amount") and (not order.get("payment_id") or order["payment_id"]==pid):
            return jsonify(status="reconciled"),200
        if not payment_matches(order,payment) or payment["id"]!=pid:
            return jsonify(error="Payment not verified"),409
        if order.get("status")=="posted" and order.get("payment_id")==pid:return jsonify(status="posted"),200
        current=active_student(order["adm_code"])
        scope={"school_id":order["school_id"],"academic_session":order["academic_session"],"adm_code":order["adm_code"],"status":"Active"}
        if not current or current["_id"]!=order["student_id"] or any(current.get(k)!=v for k,v in scope.items()):
            orders.update_one({"_id":oid,"status":{"$ne":"posted"}},{"$set":{"status":"needs_review","payment_id":pid,"reconciliation_reason":"student_session_changed"}})
            return jsonify(status="review"),200
        result=app.make_response(post_captured_payment(scope,order,pid))
        if result.status_code==200:return jsonify(status="posted"),200
        # A captured payment needing manual allocation has already been
        # recorded as needs_review. Do not retry debit or post automatically.
        if orders.find_one({"_id":oid,"status":"needs_review"}):return jsonify(status="review"),200
        return jsonify(error="Unable to post; retry"),503
    except Exception:
        app.logger.exception("Webhook reconciliation failed")
        return jsonify(error="Temporary reconciliation failure"),503


# ---------------- LOGOUT ----------------

@app.route("/logout")
def logout():
    session.clear()
    flash("You have been logged out.", "success")
    return redirect(url_for("login"))


from school_communication import communication_bp
app.register_blueprint(communication_bp)

# Phase 15.1: authenticated, read-only mobile fee APIs.
def mobile_fee_context():
    student=active_parent()
    if not student:return None,(jsonify(success=False,message="Invalid or expired login. Please login again."),401)
    return student,None

@app.route('/api/parent/fees', methods=['GET'])
def mobile_fees():
    record, error = mobile_fee_context()
    if error is not None: return error
    scope={**session_scope(record),'academic_session':record['academic_session'],'status':'Active'}
    record=recover_for_view(scope,record)
    try:
        rows = ledger(record)
        names = {k:h.get('name', k) for k,h in record['fee_heads'].items()}
        names['previous_pending'] = 'Previous Session Dues'
        return jsonify(success=True, head_payment_enabled=True, fee_version=record.get('fee_version',0), academic_session=record["academic_session"], currency='INR', amount_unit='paise', student={'adm_code':record['adm_code'], 'student_name':record.get('student_name',''), 'class':record.get('class',''), 'section':record.get('sec','')}, heads=names, periods=[{'month':m,'heads':r,'outstanding':sum(r.values()),'selectable':sum(r.values())>0} for m,r in rows.items()], total_fee=cents(record['total_fee']), previous_pending=cents(record.get('previous_pending_fee')), outstanding=sum(sum(r.values()) for r in rows.values()), payment_enabled=bool(rz), upi_enabled=bool(upi_config(record)))
    except Exception:
        app.logger.exception('Mobile fee ledger failed')
        return jsonify(success=False, message='Fee ledger unavailable'), 409

@app.route('/api/parent/fee-quote', methods=['POST'])
def mobile_fee_quote():
    record, error = mobile_fee_context()
    if error is not None: return error
    try:
        data=request_data()
        _, selected, parts, allocation, due, late = payment_quote(record, selection=data)
        return jsonify(success=True, amount_unit='paise', months=selected, parts=parts, allocation=allocation, collection_type=data.get("collection_type","month"), due=due, late=late, amount=due+late)
    except ValueError as exc:
        return jsonify(success=False, message=str(exc)),409
    except (KeyError, ArithmeticError, TypeError):
        return jsonify(success=False, message='Unable to quote selected fees'),409

@app.route('/api/parent/fee-history', methods=['GET'])
def mobile_fee_history():
    record, error = mobile_fee_context()
    if error is not None: return error
    db = master_col.database
    active = record['academic_session']
    archived = [x['session_name'] for x in db.academic_sessions.find({'school_id':record['school_id'],'status':'Archived'}) if x.get('session_name')]
    available = [active] + sorted(set(db.student_sessions.distinct('academic_session', {**session_scope(record),'academic_session':{'$in':archived}})), reverse=True)
    requested = request.args.get('academic_session', active)
    if requested not in available: return jsonify(success=False,message='Session unavailable'),404
    if requested != active:
        matches = list(db.student_sessions.find({**session_scope(record),'academic_session':requested}).limit(2))
        if len(matches)!=1: return jsonify(success=False,message='Session record unavailable'),409
        record = matches[0]
    result = []
    for t in reversed(record.get('fee_payments', [])):
        if t.get('is_cancelled') or str(t.get('status','')).lower() in ('cancelled','canceled','void','reversed'): continue
        paid, late = t.get('paid',0), t.get('late',0)
        result.append({'receipt_no':t.get('receipt_no',''), 'date':str(t.get('date','')), 'months':t.get('months',[]), 'paid':paid, 'late':late, 'total':paid+late, 'mode':t.get('mode',''), 'allocation':head_history(t)})
    try:
        rows=ledger(record)
        summary=ledger_summary(record,rows)
        names={**{k:h.get("name",k) for k,h in record["fee_heads"].items()},"previous_pending":"Previous Session Dues"}
    except (ValueError,KeyError,ArithmeticError,TypeError):
        summary=[];names={}
    return jsonify(success=True, academic_session=record["academic_session"], amount_unit='paise', transactions=result, available_sessions=available, active_session=active, periods=summary, heads=names)


# Phase 15.3: single-use mobile checkout handoff.
import hashlib
from flask import make_response

@app.post('/api/parent/mobile-checkout')
def mobile_checkout():
    record, error = mobile_fee_context()
    if error is not None: return error
    if not rz: return jsonify(success=False, message='Payment unavailable'), 503
    data=request_data()
    try:
        _,_,_,_,due,late=payment_quote(record,selection=data)
        check_reviewed_amount(data,due+late,required=data.get("collection_type")=="head")
        selection=payment_selection(data)
    except ValueError as exc:
        return jsonify(success=False, message=str(exc)),409
    except (KeyError,ArithmeticError,TypeError):
        return jsonify(success=False, message='Unable to quote selected fees'),409
    ticket = secrets.token_urlsafe(32)
    master_col.database.mobile_checkout_tickets.insert_one({
        '_id': hashlib.sha256(ticket.encode()).hexdigest(),
        'adm_code': record['adm_code'], 'school_id': record['school_id'],
        'academic_session': record['academic_session'], 'identity':identity_claim(record), 'selection':selection, 'expires_at': datetime.now(timezone.utc)+timedelta(minutes=3)})
    return jsonify(success=True, ticket=ticket)

@app.route('/mobile-checkout', methods=['GET','POST'])
def mobile_checkout_page():
    if request.method == 'GET':
        response = make_response(render_template('mobile_checkout.html'))
    else:
        ticket = request.form.get('ticket','')
        if not ticket or len(ticket)>128: abort(400)
        item = master_col.database.mobile_checkout_tickets.find_one_and_delete({
            '_id': hashlib.sha256(ticket.encode()).hexdigest(),
            'expires_at': {'$gt':datetime.now(timezone.utc)}})
        if not item: return 'Checkout link expired or already used. Return to app.', 403
        student = verify_claim(item.get('identity'))
        if not student or session_scope(student)['school_id'] != item['school_id'] or student['academic_session'] != item.get('academic_session') or student['adm_code'] != item.get('adm_code'): abort(403)
        record = master_col.database.student_sessions.find_one({**session_scope(student),'academic_session':student['academic_session']})
        if not record: abort(404)
        start_web_session(student)
        handoff_key="selection:"+secrets.token_hex(24)
        master_col.database.mobile_checkout_tickets.insert_one({
            "_id":handoff_key,"purpose":"dashboard_selection","school_id":record["school_id"],
            "adm_code":record["adm_code"],"academic_session":record["academic_session"],"student_id":record["_id"],
            "selection":item.get('selection') or {'months':item.get('months',[])},
            "expires_at":datetime.now(timezone.utc)+timedelta(minutes=3)})
        session['mobile_selection_key']=handoff_key
        response = make_response(redirect(url_for('dashboard'), code=303))
    response.headers['Cache-Control']='no-store'
    response.headers['Referrer-Policy']='no-referrer'
    return response



@app.post('/api/parent/native-order')
def native_order():
    record, error = mobile_fee_context()
    if error is not None: return error
    body = request_data()
    if body.get('academic_session') != record['academic_session']:
        return jsonify(success=False,message='Session changed. Refresh fees.'),409
    try:
        _, _, _, _, due, late = payment_quote(record, selection=body)
        if type(body.get('amount')) is not int or body.get('amount') != due+late:
            return jsonify(success=False,message='Fee amount changed. Refresh fees.'),409
    except Exception:
        return jsonify(success=False,message='Unable to quote fees'),409
    scope = {**session_scope(record),'academic_session':record['academic_session'],'status':'Active'}
    response = app.make_response(create_order_core(scope,record))
    result = response.get_json() or {}
    return jsonify(**result,success=response.status_code==200,message=result.get('error','')),response.status_code

@app.post('/api/parent/native-verify')
def native_verify():
    record,error = mobile_fee_context()
    if error is not None: return error
    scope = {**session_scope(record),'academic_session':record['academic_session'],'status':'Active'}
    response = app.make_response(verify_payment_core(scope,record))
    result = response.get_json() or {}
    return jsonify(**result,success=result.get('status')=='success',message=result.get('error','')),response.status_code

@app.post('/api/parent/payment-status')
def mobile_payment_status():
    record,error=mobile_fee_context()
    if error is not None:return error
    data=request_data()
    kind=data.get('kind');ref=data.get('id')
    if kind not in ('online','upi') or not isinstance(ref,str) or not ref or len(ref)>128:
        return jsonify(success=False,message='Invalid payment reference'),400
    collection=master_col.database.parent_payment_orders if kind=='online' else master_col.database.direct_upi_requests
    identity=order_owner({**session_scope(record),'academic_session':record['academic_session']},record)
    item=collection.find_one({'_id':ref,**identity})
    if not item:return jsonify(success=False,message='Payment reference not found. Contact school.'),404
    status=item.get('status','unknown');receipt_no=item.get('receipt_no')
    if status=='posted':
        # Only return a terminal posted status for an active ledger receipt.
        # Recheck the receipt rather than trusting a stale order status.
        token=('razorpay:' if kind=='online' else 'direct-upi:')+ref
        reference=item.get('payment_id') if kind=='online' else item.get('utr')
        receipt=next((t for t in record.get('fee_payments',[]) if t.get('receipt_no')==receipt_no and not t.get('is_cancelled') and str(t.get('status','')).lower() not in ('cancelled','canceled','void','reversed') and t.get('paid',0)+t.get('late',0)==item.get('amount') and (t.get('token')==token or (reference and (t.get('payment_details') or {}).get('payment_reference')==reference))),None)
        if not receipt:status='needs_review';receipt_no=None
    if status=='reconciled' and item.get('reconciliation_outcome') not in ('no_debit','refunded'):
        status='needs_review'
    return jsonify(success=True,status=status,receipt_no=receipt_no if status=='posted' else None,reconciliation_outcome=item.get('reconciliation_outcome') if status=='reconciled' else None)


# Direct UPI: independent of Razorpay checkout.
import re, io, base64
from urllib.parse import urlencode
import qrcode
from pymongo.errors import DuplicateKeyError
from direct_upi_routing import resolve_account
# DAKSH SCHOOL GROUP EXTENDED
from school_wing_upi import resolve as resolve_group_upi

def upi_config(record):
    # Server-side routing only; the client cannot choose the school, class or VPA.
    school = get_school(record['school_id']) or {}
    return resolve_group_upi(master_col.database,record,school)

def direct_upi(record,data):
    if not isinstance(data,dict):return jsonify(success=False,error="Invalid request",message="Invalid request"),400
    try:
        with payment_lock(master_col.database,record):
            fresh=master_col.database.student_sessions.find_one({**session_scope(record),"academic_session":record["academic_session"],"status":"Active","_id":record["_id"]})
            if not fresh:return jsonify(success=False,error="Student record unavailable",message="Student record unavailable"),404
            return direct_upi_locked(fresh,data)
    except PaymentBusy as e:return jsonify(success=False,error=str(e),message=str(e)),409
    except PyMongoError:return jsonify(success=False,error="Database temporarily unavailable",message="Database temporarily unavailable"),503

def direct_upi_locked(record, data):
    if not isinstance(data, dict):
        return jsonify(success=False,error='Invalid request',message='Invalid request'),400
    orders=master_col.database.direct_upi_requests
    refs=master_col.database.direct_upi_references
    key={k:record[k] for k in ('school_id','academic_session','adm_code')}
    owner={**key,'student_id':record['_id']}
    try:
        if data.get('action')=='submit':
            # A previously displayed QR retains its original receiving account.
            # Allow its UTR submission even if the school's settings later change.
            oid=data.get('id')
            if not isinstance(oid,str) or not re.fullmatch(r'[0-9a-f]{32}',oid):
                raise ValueError('Invalid payment request; contact school if paid')
            utr=str(data.get('utr','')).strip()
            if not re.fullmatch(r'[0-9]{12}',utr):
                raise ValueError('Enter 12 digit UPI reference')
            item=orders.find_one({'_id':oid,**owner})
            if not item:
                raise ValueError('Request unavailable; contact school if paid')
            if item.get('status') in ('pending','needs_review','posted') and item.get('utr')==utr:
                return jsonify(success=True,message='Reference already submitted. Do not pay again.')
            if item.get('status')=='reconciled' and item.get('reconciliation_outcome')=='refunded' and item.get('utr')==utr:
                return jsonify(success=True,message='Reference was reconciled by school. Check the bank refund; do not pay again.')
            late_quote=item.get('status')=='reconciled' and item.get('reconciliation_outcome')=='no_debit'
            if item.get('status')!='quoted' and not late_quote:
                raise ValueError('Request unavailable; contact school if paid')
            if late_quote and item.get('utr') and item.get('utr')!=utr:
                raise ValueError('Existing bank reference differs. Contact school.')
            # Preserve the school-wide reference reservation. Retry the same
            # reference for the same quote if an earlier update was interrupted.
            ref_id=key['school_id']+':'+utr
            try:
                refs.insert_one({'_id':ref_id,'request_id':item['_id']})
            except DuplicateKeyError:
                reservation=refs.find_one({'_id':ref_id})
                if not reservation or reservation.get('request_id')!=item['_id']:
                    raise ValueError('UPI reference already submitted. Contact school; do not pay again.')
            result=orders.update_one({'_id':item['_id'],**owner,'status':item['status']},
                                     {'$set':{'utr':utr,'status':'needs_review' if late_quote else 'pending','submitted_at':datetime.now(timezone.utc)}})
            if not result.modified_count:
                latest=orders.find_one({'_id':item['_id'],**owner})
                if not latest or latest.get('utr')!=utr or latest.get('status') not in ('pending','needs_review','posted'):
                    raise ValueError('Request changed. Contact school; do not pay again.')
            return jsonify(success=True,message='Submitted for bank verification. Do not pay again.')
        if data.get('action') not in (None,'','quote'):
            raise ValueError('Invalid UPI request')
        config=upi_config(record)
        if not config:
            msg='Direct UPI unavailable for this class. Contact school.'
            return jsonify(success=False,error=msg,message=msg),403
        rows,months,parts,allocation,due,late=payment_quote(record,selection=data)
        check_reviewed_amount(data,due+late)
        if pending_upi_blocks(record, rows, allocation):
            raise ValueError('Selected fees have a UPI payment awaiting verification. Contact school; do not pay again.')
        if rz:
            scope={**key,"status":"Active"}
            _,error=check_existing_orders(scope,record)
            if error:raise ValueError(error)
        elif master_col.database.parent_payment_orders.find_one({**owner,"status":{"$in":["created","needs_review"]}}):
            raise ValueError("Earlier online payment cannot be checked. Contact school before paying again.")
        vpa=config['upi_id'];holder=config['upi_name'];group=config['group']
        # Reuse a recent identical QR rather than creating competing requests.
        recent=orders.find({**owner,"status":"quoted","created_at":{"$gte":datetime.now(timezone.utc)-timedelta(minutes=15)}})
        reuse=None
        for item in recent:
            if item.get("allocation")==allocation and item.get("amount")==due+late and item.get("vpa")==vpa and item.get("upi_name")==holder and item.get("upi_account_group")==group:
                reuse=item
            elif allocation_overlap(item.get("allocation"),allocation):
                raise ValueError("Recent UPI QR exists. Submit UTR if paid; if unpaid retry after 15 minutes.")
        oid=reuse["_id"] if reuse else secrets.token_hex(16)
        uri='upi://pay?'+urlencode({'pa':vpa,'pn':holder,'am':f'{(due+late)/100:.2f}','cu':'INR','tn':oid})
        buf=io.BytesIO(); qrcode.make(uri).save(buf,format='PNG')
        # Snapshot the exact QR payee and class at quote time. Never overwrite
        # these fields on submit or approval, even after class/settings changes.
        if not reuse:orders.insert_one({'_id':oid,**owner,'months':months,'parts':parts,'allocation':allocation,'collection_type':data.get('collection_type','month'),'due':due,'late':late,'amount':due+late,'vpa':vpa,'upi_name':holder,'upi_account_group':group,'upi_account_group_label':config['group_label'],'class_at_quote':str(record.get('class') or ''),'section_at_quote':str(record.get('sec') or ''),'status':'quoted','created_at':datetime.now(timezone.utc)})
        return jsonify(success=True,id=oid,amount=due+late,due=due,late=late,upi_id=vpa,upi_name=holder,account_group=group,account_group_label=config['group_label'],uri=uri,qr=base64.b64encode(buf.getvalue()).decode())
    except Exception as e:
        app.logger.warning('Direct UPI request failed: %s',type(e).__name__)
        msg=str(e) if isinstance(e,ValueError) else 'Request could not be saved. If paid, contact school; do not pay again.'
        return jsonify(success=False,error=msg,message=msg),409


@app.post('/direct-upi')
def direct_upi_web():
    _,record=payment_context()
    if not record: abort(404)
    return direct_upi(record,request_data())

@app.post('/api/parent/direct-upi')
def direct_upi_mobile():
    record,error=mobile_fee_context()
    if error is not None:return error
    return direct_upi(record,request_data())


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=False)
