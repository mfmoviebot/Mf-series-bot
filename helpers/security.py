from config import Config

def is_admin(user_id):
    return bool(user_id and (user_id in Config.ADMIN_IDS or user_id == Config.OWNER_ID))
