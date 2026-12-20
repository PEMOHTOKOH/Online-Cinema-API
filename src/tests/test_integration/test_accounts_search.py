from sqlalchemy import func, select, update

from src.database.models import EmailOutbox, User
from src.database.session import session_scope
from src.tests.helpers import PASSWORD, create_movie, login, signup


def last_email():
    with session_scope() as db:
        return db.scalars(select(EmailOutbox).order_by(EmailOutbox.id.desc()).limit(1)).one()


def test_registering_an_existing_active_email_sends_a_notice(client, accounts):
    body = {"email": "reader@example.com", "password": "AnotherPassword!456"}
    response = client.post("/account/register", json=body)
    assert response.status_code == 201
    assert response.json() == {"message": "Check your email for the activation link"}
    notice = last_email()
    assert notice.recipient == "reader@example.com" and "already have an account" in notice.subject
    # The existing account is untouched: the old password still works, the new one does not.
    login(client, {"email": body["email"], "password": PASSWORD})
    assert client.post("/account/login", json=body).status_code == 401
    with session_scope() as db:
        assert db.scalar(select(func.count()).select_from(User).where(User.email == body["email"])) == 1


def test_negative_offset_is_rejected(client):
    admin_body = signup(client, "admin@example.com")
    with session_scope(write=True) as db:
        db.execute(update(User).where(User.email == admin_body["email"]).values(group_id=3))
    admin, _ = login(client, admin_body)
    assert client.get("/admin/users", headers=admin, params={"offset": -1}).status_code == 422
    assert client.get("/admin/users", headers=admin, params={"offset": 0}).status_code == 200


def test_docs_login_rejects_malformed_email(client):
    response = client.post("/docs/login", data={"email": "not-an-email", "password": "x"}, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/docs/login?message=true"


def test_search_is_case_insensitive_for_any_language_and_escapes_wildcards(client, accounts):
    _, staff = accounts
    create_movie(client, staff, name="Тіні забутих предків", description="Класика")
    create_movie(client, staff, name="ÉCOLE de nuit", description="Drama")
    create_movie(client, staff, name="Sale 50% off", description="Comedy")
    create_movie(client, staff, name="apple tree", description="Calm")

    def names(**params):
        return [item["name"] for item in client.get("/movies", params=params).json()["items"]]

    assert names(q="ТІНІ") == ["Тіні забутих предків"]
    assert names(q="école") == ["ÉCOLE de nuit"]
    assert names(q="50%") == ["Sale 50% off"]
    assert names(q="%") == ["Sale 50% off"]
    assert names(q="_") == []
    assert names(q="alex lane") != []  # matches the star name
    # Sorting ignores case ("apple" before "Sale"); accented letters follow code point order.
    assert names(sort="name", descending=False) == ["apple tree", "Sale 50% off", "ÉCOLE de nuit",
                                                     "Тіні забутих предків"]
