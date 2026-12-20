from typing import Annotated, Literal

from fastapi import APIRouter, Query
from fastapi.responses import HTMLResponse

from src.database.session import DB
from src.schemas.accounts import Change, Email, Login, Register, Reset, Token, UserUpdate
from src.security.token_manager import Admin, AuthUser
from src.services import accounts as service

router = APIRouter(tags=["Accounts"])


@router.post("/account/register", status_code=201)
def register(body: Register):
    """Create an inactive user and queue a 24-hour activation email.

    The response does not reveal whether the email is already registered.
    """
    service.register(body.email, body.password)
    return {"message": "Check your email for the activation link"}


@router.post("/account/resend-activation", status_code=202)
def resend_activation(body: Email):
    """Queue another link for inactive accounts with an expired or missing token."""
    service.resend_activation(body.email)
    return {"message": "An activation link will be emailed if eligible"}


@router.post("/account/activate")
def activate(body: Token):
    """Consume a valid activation token."""
    service.activate(body.token)
    return {"message": "Account activated"}


@router.post("/account/forgot-password", status_code=202)
def forgot_password(body: Email):
    """Queue a one-hour reset link for an active account."""
    service.forgot_password(body.email)
    return {"message": "A reset link will be emailed if eligible"}


@router.post("/account/reset-password")
def reset_password(body: Reset):
    """Reset a password, consume its token and revoke existing sessions."""
    service.reset_password(body.token, body.password)
    return {"message": "Password reset"}


@router.post("/account/change-password")
def change_password(body: Change, user: AuthUser):
    """Change the signed-in user's password and revoke existing sessions."""
    service.change_password(user.id, body.old_password, body.password)
    return {"message": "Password updated"}


def login_pair(body: Login) -> dict[str, str]:
    return service.login(body.email, body.password)


@router.post("/account/login")
def login(body: Login) -> dict[str, str]:
    """Issue a 15-minute access JWT and a seven-day refresh JWT."""
    return login_pair(body)


@router.post("/account/refresh")
def refresh(body: Token, db: DB) -> dict[str, str]:
    """Exchange a valid refresh JWT for another access JWT."""
    return service.refresh(db, body.token)


@router.post("/account/logout")
def logout(body: Token):
    """Revoke a session and invalidate both JWT types."""
    service.logout(body.token)
    return {"message": "Signed out"}


@router.get("/admin/users")
def list_users(_: Admin, db: DB, offset: Annotated[int, Query(ge=0)] = 0):
    """List registered accounts and role assignments."""
    return service.list_users(db, offset)


@router.patch("/admin/users/{user_id}")
def update_user(user_id: int, body: UserUpdate, operator: Admin):
    """Change a user's group or activation state."""
    service.update_user(operator, user_id, body.group, body.is_active)
    return {"id": user_id}


@router.get("/account/{action}", include_in_schema=False, response_class=HTMLResponse)
def email_form(action: Literal["activate", "reset-password"]):
    """Open an emailed link and require a deliberate confirmation."""
    field = '<label>New password <input id="password" type="password" required minlength="12"></label>'
    password_field = field if action == "reset-password" else ""
    return f"""<!doctype html><html lang="en"><meta charset="utf-8"><title>Online Cinema</title>
    <main><h1>Online Cinema</h1><form>{password_field}<button>Confirm</button></form>
    <p role="status"></p><a href="/docs/login">Open API console</a></main>
    <script>
    document.querySelector('form').onsubmit = async event => {{
      event.preventDefault();
      const data = {{token: new URLSearchParams(location.search).get('token')}};
      const password = document.querySelector('#password');
      if (password) data.password = password.value;
      const response = await fetch('/account/{action}', {{
        method: 'POST', headers: {{'Content-Type': 'application/json'}}, body: JSON.stringify(data)
      }});
      const result = await response.json();
      document.querySelector('[role=status]').textContent =
        response.ok ? result.message : JSON.stringify(result.detail);
    }};
    </script></html>"""
