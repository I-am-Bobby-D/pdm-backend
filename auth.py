import os
from typing import Optional
from fastapi import Depends, Header, HTTPException
from sqlmodel import Session
from db import get_session
from models import User

# For local testing only. Do not set on the server.
#DEV_USER = os.environ.get("DEV_USER")

def current_user(
	tailscale_user_login: Optional[str] = Header(default=None),
	session: Session = Depends(get_session),
) -> User:
	login = tailscale_user_login or DEV_USER
	if not login:
		raise HTTPException(401, "No Tailscale identity on this request")
	user = session.get(User, login)
	if not user:
		raise HTTPException(403, f"{login} is not a registered user")
	return user

def require(*roles):
#Use as Depends(require("engineer", "lead")) to restrict an endpoint.
	def check(user: User = Depends(current_user)) -> User:
		if user.role not in roles:
			raise HTTPException(403, f"Role '{user.role}' cannot do this")
		return user
	return check
