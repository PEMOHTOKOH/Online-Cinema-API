from pwdlib import PasswordHash

hasher = PasswordHash.recommended()


def password_policy(value: str) -> str:
    if not (any(c.islower() for c in value) and any(c.isupper() for c in value)
            and any(c.isdigit() for c in value)
            and any(not c.isalnum() and not c.isspace() for c in value)):
        raise ValueError("Use uppercase, lowercase, a number and a symbol")
    return value
