import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated

import stripe
from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from src.config.settings import base_url
from src.database.models import UserGroup
from src.database.session import initialize, session_scope
from src.routes import accounts, commerce, media, movies, profiles
from src.schemas.accounts import Login
from src.schemas.common import Text
from src.security.token_manager import AuthUser
from src.storages.s3 import StorageError, StorageObjectNotFound


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    initialize()
    yield


app = FastAPI(title="Online Cinema", version="0.1.0", lifespan=lifespan,
              docs_url=None, redoc_url=None, openapi_url=None)
app.include_router(profiles.router)
app.include_router(accounts.router)
app.include_router(movies.router)
app.include_router(commerce.router)
app.include_router(media.router)


@app.exception_handler(IntegrityError)
async def constraint(_: Request, error: IntegrityError):
    if "FOREIGN KEY" in str(error.orig):
        return JSONResponse({"detail": "A reference does not exist or is still in use"}, 409)
    return JSONResponse({"detail": "This record conflicts with existing data"}, 409)


@app.exception_handler(StorageError)
async def storage_error(_: Request, error: StorageError):
    if isinstance(error, StorageObjectNotFound):
        return JSONResponse({"detail": "The requested file was not found"}, 404)
    return JSONResponse({"detail": "File storage is temporarily unavailable. Try again later"}, 503)


@app.exception_handler(stripe.StripeError)
async def provider_error(_: Request, error: stripe.StripeError):
    code = 402 if isinstance(error, stripe.CardError) else 502
    message = ("Payment declined. Try a different card" if code == 402
               else "Could not complete the Stripe request. Check the order before retrying")
    return JSONResponse({"detail": message}, code)


@app.exception_handler(RequestValidationError)
async def invalid_request(_: Request, error: RequestValidationError):
    detail = [{key: item[key] for key in ("loc", "msg", "type")} for item in error.errors()]
    return JSONResponse({"detail": detail}, 422)


@app.get("/health", tags=["Service"])
def health():
    """Check that the service can query its database."""
    with session_scope() as db:
        db.scalar(select(UserGroup.id).limit(1))
    return {"status": "ok"}


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def home():
    return """<!doctype html><html lang="en"><meta charset="utf-8">
    <title>Online Cinema</title><h1>Online Cinema</h1>
    <p><a href="/docs/login">API console sign-in</a></p>
    <p><a href="/movies">Movie catalog (JSON)</a></p></html>"""


@app.get("/checkout-result", response_class=HTMLResponse, include_in_schema=False)
def checkout_result(order_id: int, canceled: bool = False):
    message = ("Checkout was interrupted. You can retry from your order."
               if canceled else "Check your order for confirmation after Stripe processes payment.")
    return f"""<!doctype html><html lang="en"><meta charset="utf-8"><title>Checkout</title>
    <h1>Order #{order_id}</h1><p>{message}</p>
    <p><a href="/orders/{order_id}">View order status</a></p></html>"""


@app.get("/docs/login", response_class=HTMLResponse, include_in_schema=False)
def docs_login(message: bool = False):
    notice = "<p>Invalid credentials or inactive account.</p>" if message else ""
    return f"""<!doctype html><html lang="en"><meta charset="utf-8"><title>API console</title>
    <h1>Online Cinema API console</h1>{notice}
    <form method="post">
    <label>Email <input name="email" type="email" required autocomplete="username"></label>
    <label>Password <input name="password" type="password" required autocomplete="current-password"></label>
    <button>Sign in</button></form></html>"""


@app.post("/docs/login", include_in_schema=False)
def open_docs(request: Request, email: Annotated[Text, Form()], password: Annotated[str, Form(max_length=128)]):
    from pydantic import ValidationError

    origin = request.headers.get("origin")
    if origin and origin != base_url():
        raise HTTPException(403, "Origin is not allowed")
    try:
        tokens = accounts.login_pair(Login(email=email, password=password))
    except ValidationError:
        return RedirectResponse("/docs/login?message=true", status_code=303)
    except HTTPException as error:
        if error.status_code != 401:
            raise
        return RedirectResponse("/docs/login?message=true", status_code=303)
    response = RedirectResponse("/docs", status_code=303)
    response.set_cookie("cinema_docs", tokens["access_token"], httponly=True, samesite="strict",
                        secure=os.getenv("COOKIE_SECURE", "false") == "true", max_age=900)
    return response


@app.get("/docs", include_in_schema=False)
def swagger(_: AuthUser):
    response = get_swagger_ui_html(openapi_url="/openapi.json", title="Online Cinema API")
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/openapi.json", include_in_schema=False)
def openapi(_: AuthUser):
    return JSONResponse(app.openapi(), headers={"Cache-Control": "no-store"})
