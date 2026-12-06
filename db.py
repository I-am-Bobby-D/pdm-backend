import os

from sqlalchemy import event
from sqlmodel import Session, create_engine

# Local default: ./pdm.db next to the code. In Docker this is set to /data/pdm.db.
DB_URL = os.environ.get(
	"DB_URL",
	"sqlite:////opt/pdm-api/pdm.db"
	)

# check_same_thread=False: FastAPI serves requests on several threads.
engine = create_engine(DB_URL, connect_args={"check_same_thread": False})

@event.listens_for(engine, "connect")
def _sqlite_settings(dbapi_conn, _record):
	cur = dbapi_conn.cursor()
	cur.execute("PRAGMA journal_mode=WAL") # readers never block the writer
	cur.execute("PRAGMA foreign_keys=ON") # enforce links between tables
	cur.execute("PRAGMA busy_timeout=5000") # wait up to 5 s for a lock
	cur.close()

def get_session():
#One session per request; FastAPI closes it when the request ends.
	with Session(engine) as session:
		yield session
