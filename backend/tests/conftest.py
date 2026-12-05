import os

# Tests never read a developer's .env values for these safety-relevant settings.
os.environ["APP_ENV"] = "test"
os.environ["AI_PROVIDER"] = "fake"
os.environ["EMAIL_SEND_ENABLED"] = "false"
