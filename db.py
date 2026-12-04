
import os
from pymongo import MongoClient, errors

LOCAL_URI = "mongodb://localhost:27017/"
MONGO_URI = os.getenv("MONGO_URI", LOCAL_URI)

master_collection = None
counters_collection = None
users_collection = None
students_collection = None
transport_collection = None
tran_collection = None
school_collection = None
attendance_collection = None
homework_collection = None
transaction_counters = None

tran_col = None
master_col = None

try:
    client = MongoClient(
        MONGO_URI,
        serverSelectionTimeoutMS=5000
    )

    client.admin.command("ping")
    print("MongoDB Connected Successfully")

    # SINGLE SCHOOL DATABASE
    school_db = client[
        os.getenv("SCHOOL_DB", "school_db")
    ]

    master_collection = school_db["master"]
    counters_collection = school_db["counters"]
    users_collection = school_db["users"]
    students_collection = school_db["students"]
    school_collection = school_db["school_master"]
    attendance_collection = school_db["attendance"]
    homework_collection = school_db["homework"]

    # TRANSPORT COLLECTION
    transport_collection = school_db["stand_name"]

    # TRANSACTION COLLECTIONS
    tran_collection = school_db["transactions"]
    transaction_counters = counters_collection

    # Aliases
    tran_col = tran_collection
    master_col = master_collection

    master = master_collection
    counters = counters_collection
    transport = transport_collection
    tran = tran_collection
    school_master = school_collection

    # Transaction index
    try:
        tran_collection.create_index(
            [("adm_code", 1), ("month", 1)]
        )
        print("Transaction index verified")
    except Exception as e:
        print(f"Index creation skipped: {e}")

except errors.ServerSelectionTimeoutError as e:
    print(f"MongoDB connection failed: {e}")

except Exception as e:
    print(f"Unexpected MongoDB error: {e}")


def get_school(school_id="SCHOOL001"):
    if school_collection is None:
        return {}

    return school_collection.find_one(
        {"school_id": school_id}
    ) or {}
