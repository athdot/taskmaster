import os

# Tests must not pick up a real .env from the repo folder.
os.environ["TASKMASTER_ENV_FILE"] = ""
