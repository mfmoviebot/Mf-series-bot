from pymongo import MongoClient, ASCENDING, DESCENDING, TEXT
from pymongo.errors import PyMongoError

class Database:
    def __init__(self, uri, name):
        if not uri:
            raise RuntimeError("MONGO_URI is required")
        self.client = MongoClient(uri, serverSelectionTimeoutMS=10000, connectTimeoutMS=10000)
        self.db = self.client[name]
        self.channels = self.db["channels"]
        self.files = self.db["files"]
        self.users = self.db["users"]
        self.search_history = self.db["search_history"]
        self.admin_logs = self.db["admin_logs"]

    def ping(self):
        try:
            self.client.admin.command("ping")
            return True
        except PyMongoError:
            return False

    def ensure_indexes(self):
        self.channels.create_index([("channel_id", ASCENDING)], unique=True)
        self.files.create_index([("file_unique_id", ASCENDING), ("source_channel_id", ASCENDING), ("source_message_id", ASCENDING)], unique=True)
        self.files.create_index([("title", TEXT), ("file_name", TEXT)])
        self.files.create_index([("source_channel_id", ASCENDING)])
        self.files.create_index([("series", ASCENDING), ("season", ASCENDING), ("episode", ASCENDING)])
        self.users.create_index([("user_id", ASCENDING)], unique=True)
        self.search_history.create_index([("user_id", ASCENDING), ("created_at", DESCENDING)])
        self.admin_logs.create_index([("created_at", DESCENDING)])

    def close(self):
        self.client.close()
