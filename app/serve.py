"""python -m app.serve  (what the systemd unit runs)"""
import uvicorn

from .api import create_app
from .config import Settings

if __name__ == "__main__":
    s = Settings()
    uvicorn.run(create_app(s), host=s.api_host, port=s.api_port, log_level="info")
