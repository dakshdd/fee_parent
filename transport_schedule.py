from math import isfinite
MONTHS = 'April May June July August September October November December January February March'.split()
def amount(v):
    try:
        n = float(v or 0)
        return round(n, 2) if isfinite(n) and n >= 0 else 0.0
    except (ValueError, TypeError):
        return 0.0

def rates(student):
    saved = student.get('transport_monthly_rates')
    if isinstance(saved, dict):
        return {m: amount(saved.get(m)) for m in MONTHS}
    rate = amount(student.get('transport_charges', amount(student.get('transport_total')) / 10.5))
    return dict.fromkeys(MONTHS, rate)

def transport_due(student, month):
    return round(rates(student)[month] * (0.5 if month == 'May' else 0 if month == 'June' else 1), 2)

def transport_total(student):
    return round(sum(transport_due(student, m) for m in MONTHS), 2)

def change_rates(student, month, rate):
    result = rates(student)
    for m in MONTHS[MONTHS.index(month):]:
        result[m] = amount(rate)
    return result
