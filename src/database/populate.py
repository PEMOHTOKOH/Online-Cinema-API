import argparse
import getpass
import os

from ..security.passwords import hasher, password_policy
from .session_sqlite import connect, initialize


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
    initialize()
    with connect(write=True) as db:
        user = db.execute(
            """INSERT INTO users(email,hashed_password,is_active,group_id) VALUES (?,?,1,3)
               ON CONFLICT(email) DO NOTHING RETURNING id""", (args.email.strip().lower(), hasher.hash(password))
        ).fetchone()
        if user is None:
            parser.error("Email already registered. Use an existing admin to change roles")
        db.execute("INSERT INTO carts(user_id) VALUES (?)", (user["id"],))
    print(f"Administrator created: {args.email}")


if __name__ == "__main__":
    main()
