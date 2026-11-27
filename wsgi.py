"""Production application entry point."""
import os

from app import app_for

application = app_for(os.environ["ENV_DATABASE_URL"])
