"""Shared school/parent routing. Keep identical copies in both projects."""
import re

GROUPS = {
    "junior": "Nursery to 5th",
    "senior": "6th to 12th",
}
VPA_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*@[A-Za-z0-9][A-Za-z0-9.-]*")


def valid_vpa(value):
    return isinstance(value, str) and 3 <= len(value) <= 254 and bool(VPA_PATTERN.fullmatch(value))


def class_group(class_name):
    """Class master values, including 11th-S/12th-C streams; never guess unknown classes."""
    if class_name is None or isinstance(class_name, bool):
        return None
    value = str(class_name).strip().casefold()
    if value.startswith("class "):
        value = value[6:].strip()
    preschool = re.sub(r"[\s._-]+", "", value)
    if preschool in {"prenursery", "prenur", "nursery", "nur", "lkg", "ukg", "kg",
                     "kindergarten", "lowerkg", "upperkg", "playgroup"}:
        return "junior"
    # Numeric grades, ordinal names, and stream suffixes separated by whitespace,
    # dash, slash or underscore. Only 11th/12th may carry stream suffixes.
    match = re.fullmatch(r"(1[0-2]|[1-9])(?:st|nd|rd|th)?(?:\s*[-/_]\s*([^\s].*)|\s+(.+))?", value)
    if match:
        grade = int(match.group(1))
        if (match.group(2) or match.group(3)) and grade < 11:
            return None
        return "junior" if grade <= 5 else "senior"
    roman = {"i": 1, "ii": 2, "iii": 3, "iv": 4, "v": 5, "vi": 6,
             "vii": 7, "viii": 8, "ix": 9, "x": 10, "xi": 11, "xii": 12}
    if value in roman:
        return "junior" if roman[value] <= 5 else "senior"
    return None


def normalize_account(vpa, name):
    vpa = vpa.strip() if isinstance(vpa, str) else ""
    name = name.strip() if isinstance(name, str) else ""
    if not valid_vpa(vpa) or not name or len(name) > 120 or any(ord(c) < 32 for c in name):
        return None
    return {"upi_id": vpa, "upi_name": name}


def resolve_account(school, class_name):
    """Select from verified student class and saved school configuration only.

    Before migration, keep the original single-account configuration operational.
    After a dual configuration exists, never fall back to that legacy VPA.
    """
    if school.get("direct_upi_enabled") is not True:
        return None
    if "direct_upi_accounts" not in school:
        account = normalize_account(school.get("upi_id"), school.get("upi_name") or school.get("school_name") or "School")
        return {**account, "group": "legacy", "group_label": "Legacy single account"} if account else None
    accounts = school.get("direct_upi_accounts")
    group = class_group(class_name)
    if not group or not isinstance(accounts, dict):
        return None
    # A malformed/incomplete dual configuration must fail closed, not use
    # either account accidentally. Check distinctness even if written externally.
    a, b = (accounts.get(key) for key in GROUPS)
    if not isinstance(a, dict) or not isinstance(b, dict):
        return None
    a = normalize_account(a.get("upi_id"), a.get("upi_name"))
    b = normalize_account(b.get("upi_id"), b.get("upi_name"))
    if not a or not b or a["upi_id"].casefold() == b["upi_id"].casefold():
        return None
    selected = a if group == "junior" else b
    return {**selected, "group": group, "group_label": GROUPS[group]}


def read_settings(school):
    """Admin form defaults; legacy account is shown in junior field for review."""
    if "direct_upi_accounts" not in school:
        return {
            "junior": {"upi_id": school.get("upi_id") or "", "upi_name": school.get("upi_name") or ""},
            "senior": {"upi_id": "", "upi_name": ""}
        }
    saved = school.get("direct_upi_accounts")
    if not isinstance(saved, dict):
        saved = {}
    result = {}
    for group in GROUPS:
        raw = saved.get(group)
        raw = raw if isinstance(raw, dict) else {}
        result[group] = {"upi_id": raw.get("upi_id") or "", "upi_name": raw.get("upi_name") or ""}
    return result


def validate_settings(form, enabled):
    """Allow disabling without complete settings; require two distinct VPAs to enable."""
    accounts = {}
    for group, label in GROUPS.items():
        vpa = str(form.get(group + "_upi_id") or "").strip()
        name = str(form.get(group + "_upi_name") or "").strip()
        if not enabled:
            # A disable action must always succeed, even with an incomplete
            # draft. Incomplete drafts cannot be used for any payment.
            accounts[group] = {"upi_id": vpa[:254], "upi_name": name[:120]}
        else:
            account = normalize_account(vpa, name)
            if not account:
                raise ValueError("Enter a valid UPI ID and account holder for " + label + ".")
            accounts[group] = account
    a, b = (accounts[k]["upi_id"] for k in GROUPS)
    if enabled and a.casefold() == b.casefold():
        raise ValueError("Enter two different UPI IDs, one for each class group.")
    return accounts
