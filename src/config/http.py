from fastapi import HTTPException


def fail(code: int, message: str) -> HTTPException:
    return HTTPException(code, message)


def money(cents: int) -> str:
    return f"{cents // 100}.{cents % 100:02d}"
