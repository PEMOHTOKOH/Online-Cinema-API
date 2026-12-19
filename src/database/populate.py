import argparse
import getpass
import os

from sqlalchemy import select

from src.database.models import Cart, User
from src.database.session import initialize, session_scope
from src.security.passwords import hasher, password_policy


def main() -> None:
    parser = argparse.ArgumentParser(description="Create a cinema administrator")
    parser.add_argument("email")
    args = parser.parse_args()
    password = os.getenv("CINEMA_ADMIN_PASSWORD") or getpass.getpass("Administrator password: ")
    if not 12 <= len(password) <= 128:
        parser.error("Password must have 12 to 128 characters")
    try:
        password_policy(password)
    except ValueError as error:
        parser.error(str(error))
    email = args.email.strip().lower()
    hashed = hasher.hash(password)
    initialize()
    with session_scope(write=True) as db:
        if db.scalar(select(User.id).where(User.email == email)):
            parser.error("Email already registered. Use an existing admin to change roles")
        user = User(email=email, hashed_password=hashed, is_active=True, group_id=3)
        db.add(user)
        db.flush()
        db.add(Cart(user_id=user.id))
    print(f"Administrator created: {args.email}")


if __name__ == "__main__":
    main()
