import os
from pymongo import MongoClient

LOCAL_URI="mongodb://localhost:27017/"
MONGO_URI=os.getenv("MONGO_URI",LOCAL_URI)
# PyMongo connects on the first operation, so the web process can start
# and return a controlled 503 even during a transient database outage.
client=MongoClient(MONGO_URI,serverSelectionTimeoutMS=5000,connect=False)
school_db=client[os.getenv("SCHOOL_DB","school_db")]
master_collection=master=master_col=school_db["master"]
counters_collection=counters=transaction_counters=school_db["counters"]
users_collection=school_db["users"]
students_collection=school_db["students"]
school_collection=school_master=school_db["school_master"]
attendance_collection=school_db["attendance"]
homework_collection=school_db["homework"]
transport_collection=transport=school_db["stand_name"]
tran_collection=tran_col=tran=school_db["transactions"]

def get_school(school_id="SCHOOL001"):
    return school_collection.find_one({"school_id":school_id}) or {}
