from sqlalchemy import event

from src.database.session import engines
from src.tests.helpers import create_movie


def count_queries(client, path, **kwargs):
    engine, _ = engines()
    statements = []

    def record(conn, cursor, statement, *args):
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        response = client.get(path, **kwargs)
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert response.status_code == 200
    return response.json(), len(statements)


def test_movie_list_query_count_does_not_grow_with_page_size(client, accounts):
    _, staff = accounts
    create_movie(client, staff, name="Movie 0")
    _, one_movie = count_queries(client, "/movies")

    for number in range(1, 12):
        create_movie(client, staff, name=f"Movie {number}")
    body, many_movies = count_queries(client, "/movies", params={"page_size": 50})

    assert body["total"] == 12
    assert all(item["genres"] == [{"id": 1, "name": "Mystery"}] for item in body["items"])
    assert all(item["stars"] == [{"id": 1, "name": "Alex Lane"}] for item in body["items"])
    # count + movies + one batch per relation (genres, stars, directors)
    assert one_movie == many_movies == 5
