import os

TOKEN = (
    os.environ.get('TOKEN')
    or os.environ.get('VK_TOKEN')
    or os.environ.get('BOTHOST_TOKEN')
    or ''
)
GROUP_ID = int(os.environ.get('GROUP_ID', 0) or 0)
OWNER_ID = int(os.environ.get('OWNER_ID') or os.environ.get('USER_ID') or 0)
