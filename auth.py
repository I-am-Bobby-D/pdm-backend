import os

from typing import Optional

from fastapi import Depends, Header, HTTPException
from sqlmodel import Session

from db import get_session
from models import User

# For local testing only. Do not set on the server.
PDM_ENV = os.environ.get("PDM_ENV", "production")
DEV_USER = os.environ.get("DEV_USER")

if PDM_ENV not in {"development", "test", "production"}:
	raise RuntimeError("Invalid PDM_ENV state")

if PDM_ENV == "production" and DEV_USER:
	raise RuntimeError(
		"DEV_USER cannot be enabled in production"
	)

def current_user(
	tailscale_user_login: Optional[str] = Header(default=None),
	session: Session = Depends(get_session),
) -> User:

	login = tailscale_user_login

	if not login and PDM_ENV in {"development", "test"}:
		login = DEV_USER

	if not login:
		raise HTTPException(
			401,
			"No Tailscale identity on this request"
		)

	user = session.get(User, login)

	if not user:
		raise HTTPException(
			403,
			f"{login} is not a registered user"
		)

	return user


def require_admin(user: User = Depends(current_user)) -> User:
	if not user.is_admin:
		raise HTTPException(403, "Administrator access required")
	return user


def require(*roles):
#Use as Depends(require("engineer", "lead")) to restrict an endpoint.
	def check(user: User = Depends(current_user)) -> User:
		if user.role not in roles:
			raise HTTPException(403, f"Role '{user.role}' cannot do this")
		return user
	return check
