def valid_file_message(message):
    m=message.document or message.video or message.audio
    if not m: return None
    return m
