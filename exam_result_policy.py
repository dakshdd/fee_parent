"""Shared report-card grading and subject completeness policy (School/Parent)."""
import math

DEFAULT_SUBJECTS = ('English','Hindi','Mathematics','Science','Social Science','Computer','General Knowledge')

def expected_subjects(db, scope, cls):
    doc = db.exam_configuration.find_one({**scope,'kind':'subjects','class_id':str(cls or '')})
    values = doc.get('values') if doc else DEFAULT_SUBJECTS
    if not isinstance(values,(tuple,list)) or not values or any(not isinstance(x,str) or not x.strip() for x in values):
        return ()
    return tuple(dict.fromkeys(values))

def calculate(marks, expected):
    valid = {}
    invalid = False
    for row in marks:
        try:
            subject = row['subject']
            a,b = float(row['marks']),float(row['max_marks'])
            if not isinstance(subject,str) or not subject or subject in valid or not math.isfinite(a) or not math.isfinite(b) or b<=0 or not 0<=a<=b:
                raise ValueError()
            valid[subject]=(a,b)
        except (ValueError,TypeError,KeyError,OverflowError):
            invalid=True
    total=sum(a for a,b in valid.values())
    maximum=sum(b for a,b in valid.values())
    pct=round(total/maximum*100,2) if maximum else 0
    if invalid or not expected or set(valid)!=set(expected):
        return total,maximum,pct,'','INCOMPLETE'
    grade='A+' if pct>=90 else 'A' if pct>=80 else 'B+' if pct>=70 else 'B' if pct>=60 else 'C' if pct>=50 else 'D' if pct>=40 else 'F'
    return total,maximum,pct,grade,'PASS' if pct>=40 else 'FAIL'
