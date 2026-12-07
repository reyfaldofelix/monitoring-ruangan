from app import create_app
from app.config import load_config

cfg = load_config()
application = create_app(cfg)
