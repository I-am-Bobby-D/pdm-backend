import sys
from sqlmodel import Session
from db import engine
from models import User
# Usage: python add_user.py <tailscale-login> "<Full Name>" <viewer|engineer|lead>
login, name, role = sys.argv[1:4]
with Session(engine) as s:
	s.merge(User(login=login, name=name, role=role)) # insert or update
	s.commit()
print(f"Saved {login} as {role}")
