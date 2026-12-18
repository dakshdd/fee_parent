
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
from werkzeug.security import check_password_hash

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

from db import (
    master_col, counters_collection,
    tran_collection as tran_col,
    get_school, attendance_collection
)
from parent_homework import homework_bp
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
app.secret_key = os.environ.get("FLASK_SECRET_KEY", "change-this-secret-key")
app.register_blueprint(homework_bp)

KEY = os.environ.get("RAZORPAY_KEY_ID", "").strip()
SECRET = os.environ.get("RAZORPAY_KEY_SECRET", "").strip()
rz = razorpay.Client(auth=(KEY, SECRET)) if KEY and SECRET else None


def money(x):
    try:
        return round(float(x or 0), 2)
    except (TypeError, ValueError):
        return 0.0


def school():
    s = get_school() or {}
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
        d = request.get_json() or {}
        adm = str(d.get("adm_code", "")).strip().upper()
        pwd = str(d.get("password", "")).strip()

        if not adm or not pwd:
            return jsonify(success=False, message="Admission Code and Password required"), 400

        s = active_student(adm)

        if not s:
            return jsonify(success=False, message="Invalid Admission Code"), 401

        if not s.get("password_hash") or not check_password_hash(s["password_hash"], pwd):
            return jsonify(success=False, message="Incorrect Password"), 401

        record = master_col.database.student_sessions.find_one({**session_scope(s), "academic_session": s["academic_session"], "status":"Active"})
        if not record:
            return jsonify(success=False, message="Active student session not found"), 404
        s = {**s, **{k: record[k] for k in ("class", "sec", "student_name") if k in record}}
        token = URLSafeTimedSerializer(
            app.secret_key,
            salt="parent-homework"
        ).dumps({"adm_code": adm})

        sc = school()

        return jsonify({
            "success": True,
            "academic_session": s["academic_session"],
            "token": token,
            "adm_code": adm,
            "student_name": s.get("student_name", ""),
            "class": s.get("class", ""),
            "section": s.get("sec", s.get("section", "")),
            "father_name": s.get("father_name", ""),
            "photo": s.get("photo", ""),
            "school_name": sc.get("name", ""),
            "school_address": sc.get("address", ""),
            "school_phone": sc.get("phone", ""),
            "school_email": sc.get("email", "")
        }), 200

    except Exception:
        app.logger.exception("Parent API login failed")
        return jsonify(success=False, message="Unable to process login"), 500


@app.route("/api/parent/photo", methods=["GET"])
def parent_photo_api():
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        return jsonify(success=False), 401
    try:
        data = URLSafeTimedSerializer(app.secret_key, salt="parent-homework").loads(auth[7:].strip(), max_age=30 * 24 * 60 * 60)
        adm = data["adm_code"]
    except Exception:
        return jsonify(success=False), 401
    student = active_student(adm)
    if not student or not str(student.get("photo") or "").startswith("mongodb:"):
        return jsonify(success=False), 404
    doc = photos.find_one({"_id": adm})
    if not doc:
        return jsonify(success=False), 404
    return Response(bytes(doc["photo"]), mimetype="image/jpeg", headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


# ---------------- PARENT ATTENDANCE API ----------------

@app.route("/api/parent/attendance", methods=["GET"])
def parent_attendance_api():
    try:
        auth = request.headers.get("Authorization", "")
        token = auth.replace("Bearer ", "", 1).strip()

        if not token:
            return jsonify(
                success=False,
                message="Login token missing"
            ), 401

        serializer = URLSafeTimedSerializer(
            app.secret_key,
            salt="parent-homework"
        )

        try:
            token_data = serializer.loads(
                token,
                max_age=30 * 24 * 60 * 60
            )
        except Exception:
            return jsonify(
                success=False,
                message="Invalid or expired token"
            ), 401

        adm = str(token_data.get("adm_code", "")).strip().upper()

        student = active_student(adm)

        if not student:
            return jsonify(
                success=False,
                message="Student not found"
            ), 404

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
                "photo": student.get("photo", "")
            },
            "academic_session":student["academic_session"],
            "attendance": attendance
        }), 200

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
        auth = request.headers.get("Authorization", "")
        token = auth.replace("Bearer ", "", 1).strip()

        if not token:
            return jsonify(success=False, message="Login token missing"), 401

        serializer = URLSafeTimedSerializer(
            app.secret_key,
            salt="parent-homework"
        )

        try:
            token_data = serializer.loads(token, max_age=30 * 24 * 60 * 60)
        except Exception:
            return jsonify(success=False, message="Invalid or expired token"), 401

        adm = str(token_data.get("adm_code", "")).strip().upper()

        student = active_student(adm)

        if not student:
            return jsonify(success=False, message="Student not found"), 404

        mc = master_col.database["marks"]

        exam_docs = list(mc.find({**session_scope(student), "academic_session":student["academic_session"]}))

        exams = sorted(set(
            str(x.get("exam", "")).strip()
            for x in exam_docs if x.get("exam")
        ))

        exam = request.args.get("exam", "").strip()

        if not exam or exam not in exams:
            exam = exams[0] if exams else ""

        school_id = student.get("school_id", "SCH001")

        marks = list(mc.find({
            "adm_code": adm,
            "exam": exam,
            "academic_session":student["academic_session"],
            "school_id": school_id
        }).sort("subject", 1)) if exam else []

        def num(value):
            try:
                return float(value or 0)
            except (TypeError, ValueError):
                return 0.0

        total = sum(num(x.get("marks")) for x in marks)
        maximum = sum(num(x.get("max_marks")) for x in marks)

        percentage = round(total / maximum * 100, 2) if maximum else 0

        grade = (
            "A+" if percentage >= 90 else
            "A" if percentage >= 80 else
            "B+" if percentage >= 70 else
            "B" if percentage >= 60 else
            "C" if percentage >= 50 else
            "D" if percentage >= 40 else "F"
        )

        result = "PASS" if percentage >= 40 and maximum else "FAIL"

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

    except Exception:
        app.logger.exception("Parent report card API failed")
        return jsonify(success=False, message="Unable to load report card"), 500


# ---------------- WEB LOGIN ----------------

@app.route("/", methods=["GET", "POST"])
def login():

    if request.method == "POST":
        adm = request.form.get("adm_code", "").strip().upper()
        pwd = request.form.get("password", "")
        s = active_student(adm)

        if s and s.get("password_hash") and check_password_hash(s["password_hash"], pwd):
            session.clear()
            session["admission_code"] = adm
            return redirect(url_for("dashboard"))

        flash("Invalid login credentials", "error")

    return render_template("parent_login.html", school=school())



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

def active_student(adm):
    if not adm: return None
    db = master_col.database
    matches = []
    for config in db.academic_sessions.find({"status":"Active", "start_year":{"$gte":2027}}):
        year = config.get("start_year")
        name = config.get("session_name")
        if not isinstance(year, int) or name != f"{year}-{year+1}": continue
        if db.academic_sessions.count_documents({"school_id":config["school_id"],"status":"Active"}) != 1: continue
        matches.extend(db.student_sessions.find({"adm_code":adm,"school_id":config["school_id"],"academic_session":name,"status":"Active"}).limit(2))
        if len(matches)>1: return None
    return matches[0] if len(matches)==1 else None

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
        history.append(dict(receipt=t.get("receipt_no", ""), date=t.get("date"), months=", ".join(t.get("months", [])), paid=t.get("paid",0)/100, fine=t.get("late",0)/100))
    session.setdefault("payment_csrf", secrets.token_urlsafe(32))
    return render_template("session_dashboard.html", mobile_months=session.pop("mobile_months", []), payment_csrf=session["payment_csrf"], payment_enabled=bool(rz), upi_enabled=bool(upi_config(record)), student={**student, **{k:record[k] for k in ("class","sec","student_name") if k in record}}, school=school(), selected=record["academic_session"], rows=rows, names=names, history=history, status=record.get("status",""), total=sum(sum(r.values()) for r in rows.values())/100)

@app.route("/student-photo")
def web_student_photo():
    adm = session.get("admission_code")
    if not adm: abort(401)
    student = active_student(adm) or {}
    doc = photos.find_one({"_id":adm}) if str(student.get("photo") or "").startswith("mongodb:") else None
    if not doc: abort(404)
    return Response(bytes(doc["photo"]), mimetype="image/jpeg", headers={"Cache-Control":"private, no-store", "X-Content-Type-Options":"nosniff"})


# ---------------- DASHBOARD ----------------

@app.route("/dashboard")
def dashboard():
    if "admission_code" not in session:
        return redirect(url_for("login"))

    adm = session["admission_code"]
    s = active_student(adm)

    if not s:
        flash("Student record not found", "error")
        return redirect(url_for("login"))

    record = master_col.database.student_sessions.find_one({**session_scope(s), "academic_session": s["academic_session"], "status":"Active"})
    if not record:
        return "Active student session not found. Please contact school.", 404
    session["fee_session"] = record["academic_session"]
    return session_view(s, record)


def payment_context():
    adm = session.get("admission_code")
    student = active_student(adm) if adm else None
    if not student: abort(401)
    if session.get("fee_session") != student["academic_session"]: abort(409)
    if not secrets.compare_digest(session.get("payment_csrf", "!"), request.headers.get("X-CSRF-Token", "")): abort(403)
    scope = {**session_scope(student), "academic_session": student["academic_session"], "status":"Active"}
    return scope, master_col.database.student_sessions.find_one(scope)

def payment_quote(record, months):
    if not isinstance(months, list) or not months or any(m not in MONTHS for m in months): raise ValueError("Select valid months")
    rows = ledger(record)
    selected, parts = selection_breakdown(rows, months)
    allocation = {m: {k:v for k,v in rows[m].items() if v} for m in selected}
    due = sum(parts.values())
    late = sum(max(0, (datetime.now(IST).date()-date(int(record["academic_session"].split("-")[0])+(MONTHS.index(m)>=9),(MONTHS.index(m)+3)%12+1,10)).days)*500 for m in selected if m in MONTHS)
    if due <= 0: raise ValueError("No outstanding fee")
    return rows, selected, parts, allocation, due, late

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


@app.route("/create_order", methods=["POST"])
def create_order():
    scope, record = payment_context()
    return create_order_core(scope, record)

def create_order_core(scope, record):
    order_scope = {k: v for k, v in scope.items() if k != "status"}
    if not rz: return jsonify(error="Razorpay not configured"), 503
    if not record: return jsonify(error="Student session missing"), 404
    try:
        rows, selected, parts, allocation, due, late = payment_quote(record, (request.get_json(silent=True) or {}).get("months"))
        orders = master_col.database.parent_payment_orders
        if orders.find_one({**order_scope,"student_id":record["_id"],"status":"needs_review"}):
            return jsonify(error="Previous payment needs review. Contact school before paying again."),409
        reusable = None
        for pending in orders.find({**order_scope,"student_id":record["_id"],"status":"created"}):
            remote = rz.order.fetch(pending["_id"])
            if remote.get("amount") != pending["amount"] or remote.get("currency") != "INR":
                return jsonify(error="Earlier order details mismatch. Contact school."),409
            attempts = remote.get("attempts", 0)
            if attempts or remote.get("status") != "created":
                result = rz.order.payments(pending["_id"])
                items = result.get("items", [])
                if len(items) != attempts or result.get("count") != len(items):
                    return jsonify(error="Earlier payment status is not yet clear. Try again later."),409
                captured = [x for x in items if x.get("status") == "captured"]
                if captured:
                    if len(captured) != 1 or any(x.get("status") not in ("failed", "captured") for x in items):
                        return jsonify(error="Earlier payment needs reconciliation. Do not pay again."),409
                    payment = rz.payment.fetch(captured[0]["id"])
                    if payment.get("order_id") != pending["_id"] or payment.get("amount") != pending["amount"] or payment.get("currency") != "INR" or payment.get("status") != "captured":
                        return jsonify(error="Earlier payment details mismatch. Do not pay again."),409
                    response = app.make_response(post_captured_payment(scope, pending, payment["id"]))
                    if response.status_code == 200:
                        return jsonify(error="Earlier payment verified and posted. Refresh fees before paying again."),409
                    return response
                if remote.get("status") != "created" or not items or any(x.get("status") != "failed" for x in items):
                    return jsonify(error="Earlier payment is still unconfirmed. Try again later; do not pay twice."),409
            if pending["amount"] == due+late and pending["allocation"] == allocation and pending["parts"] == parts:
                reusable = pending
            elif attempts:
                return jsonify(error="Earlier failed order has a different fee selection. Retry the original selection or contact school."),409
        # Reconcile existing captured Razorpay orders above first. Never start
        # another checkout for fees that still have an overlapping UPI reference.
        if pending_upi_blocks(record, rows, allocation):
            return jsonify(error="Selected fees have a UPI payment awaiting verification. Contact school; do not pay again."),409
        if reusable:
            return jsonify(order_id=reusable["_id"],key=KEY,amount=due+late,parts=parts,late=late)
        order = rz.order.create({"amount":due+late,"currency":"INR","receipt":secrets.token_hex(16),"notes":{"adm_code":scope["adm_code"],"school_id":scope["school_id"],"academic_session":scope["academic_session"]}})
        master_col.database.parent_payment_orders.insert_one({"_id":order["id"], **order_scope,"student_id":record["_id"],"months":selected,"parts":parts,"allocation":allocation,"due":due,"late":late,"amount":due+late,"status":"created","created_at":datetime.now(timezone.utc)})
        return jsonify(order_id=order["id"],key=KEY,amount=due+late,parts=parts,late=late)
    except Exception:
        app.logger.exception("Order creation failed")
        return jsonify(error="Unable to create payment order. Reload and try again."), 409

@app.route("/verify_payment", methods=["POST"])
def verify_payment():
    scope, record = payment_context()
    return verify_payment_core(scope, record)

def verify_payment_core(scope, record):
    order_scope = {k: v for k, v in scope.items() if k != "status"}
    if not rz or not record: return jsonify(error="Payment unavailable"), 503
    data=request.get_json(silent=True) or {}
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
        if payment.get("order_id")!=order["_id"] or payment.get("amount")!=order["amount"] or payment.get("currency")!="INR" or payment.get("status")!="captured":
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
    orders=master_col.database.parent_payment_orders
    col=master_col.database.student_sessions
    token="razorpay:"+order["_id"]
    orders.update_one({"_id":order["_id"]},{"$set":{"payment_id":pid}})
    try:
        for attempt in range(4):
            record=col.find_one({**scope,"_id":order["student_id"]})
            for t in record.get("fee_payments",[]):
                if t.get("token")==token:
                    orders.update_one({"_id":order["_id"]},{"$set":{"status":"posted","receipt_no":t["receipt_no"]}})
                    flag_cleared_upi_after_razorpay(scope, order)
                    return jsonify(status="success",receipt_no=t["receipt_no"])
            rows=ledger(record)
            if any(rows.get(m,{}).get(k,0)<v for m,heads in order["allocation"].items() for k,v in heads.items()): break
            heads={}
            for values in order["allocation"].values():
                for k,v in values.items(): heads[k]=heads.get(k,0)+v
            payment_now=datetime.now(IST)
            t={"token":token,"receipt_no":receipt(),"adm_code":scope["adm_code"],"student_name":record["student_name"],"class":record["class"],"section":record["sec"],"months":order["months"],"due_breakdown":order["parts"],"payment_details":{"payment_reference":pid,"razorpay_order_id":order["_id"]},"allocation":order["allocation"],"heads":heads,"labels":{**{k:h.get("name",k) for k,h in record["fee_heads"].items()},"previous_pending":"Previous Session Dues"},"paid":order["due"],"late":order["late"],"due":order["due"],"date":payment_now.replace(tzinfo=None),"date_utc":payment_now.astimezone(timezone.utc),"date_ist":payment_now.isoformat(timespec="seconds"),"mode":"Online","remark":"Parent Razorpay payment","collected_by":"Parent Portal","is_cancelled":False}
            newbal=sum(sum(r.values()) for r in rows.values())-order["due"]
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
    auth = request.headers.get('Authorization', '')
    if not auth.startswith('Bearer '):
        return None, (jsonify(success=False, message='Login required'), 401)
    try:
        data = URLSafeTimedSerializer(app.secret_key, salt='parent-homework').loads(auth[7:].strip(), max_age=30*24*60*60)
        adm = data['adm_code']
    except Exception:
        return None, (jsonify(success=False, message='Invalid or expired token'), 401)
    student = active_student(adm)
    if not student:
        return None, (jsonify(success=False, message='Student not found'), 404)
    record = master_col.database.student_sessions.find_one({**session_scope(student), 'academic_session': student['academic_session'], 'status':'Active'})
    if not record:
        return None, (jsonify(success=False, message='Student session not found'), 404)
    return record, None

@app.route('/api/parent/fees', methods=['GET'])
def mobile_fees():
    record, error = mobile_fee_context()
    if error is not None: return error
    try:
        rows = ledger(record)
        names = {k:h.get('name', k) for k,h in record['fee_heads'].items()}
        names['previous_pending'] = 'Previous Session Dues'
        return jsonify(success=True, academic_session=record["academic_session"], currency='INR', amount_unit='paise', student={'adm_code':record['adm_code'], 'student_name':record.get('student_name',''), 'class':record.get('class',''), 'section':record.get('sec','')}, heads=names, periods=[{'month':m,'heads':r,'outstanding':sum(r.values()),'selectable':m in MONTHS and sum(r.values())>0} for m,r in rows.items()], total_fee=cents(record['total_fee']), previous_pending=cents(record.get('previous_pending_fee')), outstanding=sum(sum(r.values()) for r in rows.values()), payment_enabled=bool(rz), upi_enabled=bool(upi_config(record)))
    except Exception:
        app.logger.exception('Mobile fee ledger failed')
        return jsonify(success=False, message='Fee ledger unavailable'), 409

@app.route('/api/parent/fee-quote', methods=['POST'])
def mobile_fee_quote():
    record, error = mobile_fee_context()
    if error is not None: return error
    try:
        _, selected, parts, _, due, late = payment_quote(record, (request.get_json(silent=True) or {}).get('months'))
        return jsonify(success=True, amount_unit='paise', months=selected, parts=parts, due=due, late=late, amount=due+late)
    except Exception:
        return jsonify(success=False, message='Unable to quote selected months'), 409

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
        result.append({'receipt_no':t.get('receipt_no',''), 'date':str(t.get('date','')), 'months':t.get('months',[]), 'paid':paid, 'late':late, 'total':paid+late, 'mode':t.get('mode','')})
    return jsonify(success=True, academic_session=record["academic_session"], amount_unit='paise', transactions=result, available_sessions=available, active_session=active)


# Phase 15.3: single-use mobile checkout handoff.
import hashlib
from flask import make_response

@app.post('/api/parent/mobile-checkout')
def mobile_checkout():
    record, error = mobile_fee_context()
    if error is not None: return error
    if not rz: return jsonify(success=False, message='Payment unavailable'), 503
    months = (request.get_json(silent=True) or {}).get('months')
    try:
        payment_quote(record, months)
    except Exception:
        return jsonify(success=False, message='Unable to quote selected months'), 409
    ticket = secrets.token_urlsafe(32)
    master_col.database.mobile_checkout_tickets.insert_one({
        '_id': hashlib.sha256(ticket.encode()).hexdigest(),
        'adm_code': record['adm_code'], 'school_id': record['school_id'],
        'academic_session': record['academic_session'], 'months': months, 'expires_at': datetime.now(timezone.utc)+timedelta(minutes=3)})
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
        student = active_student(item['adm_code'])
        if not student or session_scope(student)['school_id'] != item['school_id'] or student['academic_session'] != item.get('academic_session'): abort(403)
        record = master_col.database.student_sessions.find_one({**session_scope(student),'academic_session':student['academic_session']})
        if not record: abort(404)
        session.clear()
        session['admission_code'] = item['adm_code']
        session['mobile_months'] = item['months']
        response = make_response(redirect(url_for('dashboard'), code=303))
    response.headers['Cache-Control']='no-store'
    response.headers['Referrer-Policy']='no-referrer'
    return response



@app.post('/api/parent/native-order')
def native_order():
    record, error = mobile_fee_context()
    if error is not None: return error
    body = request.get_json(silent=True) or {}
    if body.get('academic_session') != record['academic_session']:
        return jsonify(success=False,message='Session changed. Refresh fees.'),409
    try:
        _, _, _, _, due, late = payment_quote(record, body.get('months'))
        if body.get('amount') != due+late:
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


# Direct UPI: independent of Razorpay checkout.
import re, io, base64
from urllib.parse import urlencode
import qrcode
from pymongo.errors import DuplicateKeyError
from direct_upi_routing import resolve_account

def upi_config(record):
    # Server-side routing only; the client cannot choose the school, class or VPA.
    school = get_school(record['school_id']) or {}
    return resolve_account(school, record.get('class'))

def direct_upi(record, data):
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
            if item.get('status')!='quoted':
                raise ValueError('Request unavailable; contact school if paid')
            # Preserve the school-wide reference reservation. Retry the same
            # reference for the same quote if an earlier update was interrupted.
            ref_id=key['school_id']+':'+utr
            try:
                refs.insert_one({'_id':ref_id,'request_id':item['_id']})
            except DuplicateKeyError:
                reservation=refs.find_one({'_id':ref_id})
                if not reservation or reservation.get('request_id')!=item['_id']:
                    raise ValueError('UPI reference already submitted. Contact school; do not pay again.')
            result=orders.update_one({'_id':item['_id'],**owner,'status':'quoted'},
                                     {'$set':{'utr':utr,'status':'pending','submitted_at':datetime.now(timezone.utc)}})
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
        rows,months,parts,allocation,due,late=payment_quote(record,data.get('months'))
        if pending_upi_blocks(record, rows, allocation):
            raise ValueError('Selected fees have a UPI payment awaiting verification. Contact school; do not pay again.')
        oid=secrets.token_hex(16)
        vpa=config['upi_id']; holder=config['upi_name']; group=config['group']
        uri='upi://pay?'+urlencode({'pa':vpa,'pn':holder,'am':f'{(due+late)/100:.2f}','cu':'INR','tn':oid})
        buf=io.BytesIO(); qrcode.make(uri).save(buf,format='PNG')
        # Snapshot the exact QR payee and class at quote time. Never overwrite
        # these fields on submit or approval, even after class/settings changes.
        orders.insert_one({'_id':oid,**owner,'months':months,'parts':parts,'allocation':allocation,'due':due,'late':late,'amount':due+late,'vpa':vpa,'upi_name':holder,'upi_account_group':group,'class_at_quote':str(record.get('class') or ''),'section_at_quote':str(record.get('sec') or ''),'status':'quoted','created_at':datetime.now(timezone.utc)})
        return jsonify(success=True,id=oid,amount=due+late,upi_id=vpa,upi_name=holder,account_group=group,account_group_label=config['group_label'],uri=uri,qr=base64.b64encode(buf.getvalue()).decode())
    except Exception as e:
        app.logger.warning('Direct UPI request failed: %s',type(e).__name__)
        msg=str(e) if isinstance(e,ValueError) else 'Request could not be saved. If paid, contact school; do not pay again.'
        return jsonify(success=False,error=msg,message=msg),409

@app.post('/direct-upi')
def direct_upi_web():
    _,record=payment_context()
    if not record: abort(404)
    return direct_upi(record,request.get_json(silent=True) or {})

@app.post('/api/parent/direct-upi')
def direct_upi_mobile():
    record,error=mobile_fee_context()
    if error is not None:return error
    return direct_upi(record,request.get_json(silent=True) or {})


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=False)
