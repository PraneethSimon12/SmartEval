import os
import sys

# Add project root to Python path
ROOT_DIR = os.path.dirname(os.path.dirname(__file__))
sys.path.append(ROOT_DIR)

from app import app as flask_app

app = flask_app
