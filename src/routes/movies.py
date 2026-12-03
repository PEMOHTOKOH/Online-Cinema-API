import sqlite3
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Query

from ..config.http import fail, money
from ..database.session_sqlite import DB, connect, found
from ..schemas.movies import Comment, FilterQuery, Filters, Movie, Rating, Reaction, Reference, ReferenceBody
from ..security.token_manager import Moderator, User

router = APIRouter(tags=["Catalog"])
RELATIONS = {"genres": "genre", "stars": "star", "directors": "director"}
SORTS = {"price": "m.price", "year": "m.year", "popularity": "m.votes",
         "imdb": "m.imdb", "name": "casefold(m.name)"}


def find_movie(db: sqlite3.Connection, movie_id: int) -> sqlite3.Row:
    return found(db.execute("SELECT * FROM movies WHERE id=?", (movie_id,)).fetchone(), "Movie not found")


def serialize_movie(db: sqlite3.Connection, movie: sqlite3.Row) -> dict[str, object]:
    result = dict(movie)
    result["price"] = money(movie["price"])
    result["available"] = bool(movie["available"])
    for table, ref in RELATIONS.items():
        result[table] = [dict(row) for row in db.execute(
            f"""SELECT r.* FROM {table} r JOIN movie_{table} mr ON mr.{ref}_id=r.id
                WHERE mr.movie_id=? ORDER BY r.name""", (movie["id"],)
        )]
    return result


def search(db: sqlite3.Connection, filters: Filters, user_id: int | None = None):
    conditions: list[str] = []
    args: list[object] = []
    if user_id is not None:
        conditions.append("EXISTS (SELECT 1 FROM favorites f WHERE f.movie_id=m.id AND f.user_id=?)")
        args.append(user_id)
    for expression, value in [
        ("m.year=?", filters.year), ("m.imdb>=?", filters.min_imdb),
        ("EXISTS (SELECT 1 FROM movie_genres g WHERE g.movie_id=m.id AND g.genre_id=?)", filters.genre_id),
    ]:
        if value is not None:
            conditions.append(expression)
            args.append(value)
    if filters.q:
        conditions.append("""(instr(casefold(m.name),casefold(?)) OR instr(casefold(m.description),casefold(?))
            OR EXISTS (SELECT 1 FROM movie_stars ms JOIN stars s ON s.id=ms.star_id
                       WHERE ms.movie_id=m.id AND instr(casefold(s.name),casefold(?)))
            OR EXISTS (SELECT 1 FROM movie_directors md JOIN directors d ON d.id=md.director_id
                       WHERE md.movie_id=m.id AND instr(casefold(d.name),casefold(?))))""")
        args.extend([filters.q] * 4)
    where = " AND ".join(conditions) or "1"
    order = "DESC" if filters.descending else "ASC"
    total = db.execute(f"SELECT COUNT(*) FROM movies m WHERE {where}", args).fetchone()[0]
    rows = db.execute(
        f"""SELECT m.* FROM movies m WHERE {where}
            ORDER BY {SORTS[filters.sort]} {order},m.id LIMIT ? OFFSET ?""",
        [*args, filters.page_size, (filters.page - 1) * filters.page_size],
    )
    return {"total": total, "page": filters.page, "page_size": filters.page_size,
            "items": [serialize_movie(db, row) for row in rows]}


@router.get("/movies")
def movies(filters: FilterQuery, db: DB):
    """Browse, search, filter and sort the movie catalog."""
    return search(db, filters)


@router.get("/movies/{movie_id}")
def detail(movie_id: int, db: DB):
    """Get a movie, its credits and audience ratings."""
    result = serialize_movie(db, find_movie(db, movie_id))
    summary = db.execute(
        """SELECT COUNT(CASE WHEN reaction=1 THEN 1 END) AS likes,
           COUNT(CASE WHEN reaction=-1 THEN 1 END) AS dislikes,AVG(rating) AS average_rating
           FROM reviews WHERE movie_id=?""", (movie_id,)
    ).fetchone()
    return {**result, **dict(summary)}


@router.get("/genres")
def genres(db: DB):
    """List genres and their movie counts."""
    return [dict(row) for row in db.execute(
        """SELECT g.*,COUNT(m.movie_id) AS movie_count FROM genres g
           LEFT JOIN movie_genres m ON m.genre_id=g.id GROUP BY g.id ORDER BY g.name"""
    )]


@router.get("/favorites")
def favorites(filters: FilterQuery, db: DB, user: User):
    """Apply catalog search, filters and sorting to personal favorites."""
    return search(db, filters, user["id"])


@router.put("/favorites/{movie_id}", status_code=204)
def add_favorite(movie_id: int, user: User):
    """Save a movie to favorites."""
    with connect(write=True) as db:
        find_movie(db, movie_id)
        db.execute("INSERT OR IGNORE INTO favorites(user_id,movie_id) VALUES (?,?)", (user["id"], movie_id))


@router.delete("/favorites/{movie_id}", status_code=204)
def remove_favorite(movie_id: int, user: User):
    """Remove a movie from favorites."""
    with connect(write=True) as db:
        db.execute("DELETE FROM favorites WHERE user_id=? AND movie_id=?", (user["id"], movie_id))


def review(user_id: int, movie_id: int, column: Literal["reaction", "rating"], value: int | None) -> None:
    with connect(write=True) as db:
        find_movie(db, movie_id)
        db.execute(
            f"""INSERT INTO reviews(user_id,movie_id,{column}) VALUES (?,?,?)
                ON CONFLICT(user_id,movie_id) DO UPDATE SET {column}=excluded.{column}""",
            (user_id, movie_id, value),
        )


@router.put("/movies/{movie_id}/reaction", status_code=204)
def react(movie_id: int, body: Reaction, user: User):
    """Like (+1), dislike (-1), or clear a reaction (null)."""
    review(user["id"], movie_id, "reaction", body.value)


@router.put("/movies/{movie_id}/rating", status_code=204)
def rate(movie_id: int, body: Rating, user: User):
    """Set a personal score from 1 to 10, or clear it with null."""
    review(user["id"], movie_id, "rating", body.value)


@router.get("/movies/{movie_id}/comments")
def comments(movie_id: int, db: DB, after_id: Annotated[int, Query(ge=0)] = 0):
    """Read up to 100 comments after the given ID."""
    find_movie(db, movie_id)
    return [dict(row) for row in db.execute(
        """SELECT c.*,(SELECT COUNT(*) FROM comment_likes l WHERE l.comment_id=c.id) AS likes
           FROM comments c WHERE c.movie_id=? AND c.id>? ORDER BY c.id LIMIT 100""", (movie_id, after_id)
    )]


@router.post("/movies/{movie_id}/comments", status_code=201)
def comment(movie_id: int, body: Comment, user: User):
    """Post a comment or reply and notify the parent comment's author."""
    with connect(write=True) as db:
        find_movie(db, movie_id)
        parent = None
        if body.parent_id is not None:
            parent = found(db.execute("SELECT * FROM comments WHERE id=? AND movie_id=?",
                                      (body.parent_id, movie_id)).fetchone(), "Parent comment not found")
        row = db.execute(
            "INSERT INTO comments(user_id,movie_id,parent_id,text) VALUES (?,?,?,?) RETURNING *",
            (user["id"], movie_id, body.parent_id, body.text),
        ).fetchone()
        if parent and parent["user_id"] != user["id"]:
            db.execute("INSERT INTO notifications(user_id,comment_id,kind) VALUES (?,?,'reply')",
                       (parent["user_id"], row["id"]))
        return dict(row)


@router.put("/comments/{comment_id}/like", status_code=204)
def like_comment(comment_id: int, user: User):
    """Like a comment once and notify its author."""
    with connect(write=True) as db:
        row = found(db.execute("SELECT * FROM comments WHERE id=?", (comment_id,)).fetchone())
        inserted = db.execute("INSERT OR IGNORE INTO comment_likes VALUES (?,?)", (user["id"], comment_id))
        if inserted.rowcount and row["user_id"] != user["id"]:
            db.execute("INSERT INTO notifications(user_id,comment_id,kind) VALUES (?,?,'like')",
                       (row["user_id"], comment_id))


@router.get("/notifications")
def notifications(user: User, db: DB, before_id: Annotated[int | None, Query(gt=0)] = None):
    """Read personal notifications, newest first."""
    return [dict(row) for row in db.execute(
        "SELECT * FROM notifications WHERE user_id=? AND (? IS NULL OR id<?) ORDER BY id DESC LIMIT 100",
        (user["id"], before_id, before_id),
    )]


@router.put("/notifications/{notification_id}/read", status_code=204)
def read_notification(notification_id: int, user: User):
    """Mark a personal notification as read."""
    with connect(write=True) as db:
        updated = db.execute("UPDATE notifications SET is_read=1 WHERE id=? AND user_id=?",
                             (notification_id, user["id"]))
        if not updated.rowcount:
            raise fail(404, "Notification not found")


def save_movie(body: Movie, movie_id: int | None = None):
    values = (body.name, body.year, body.time, body.imdb, body.votes, body.meta_score, body.gross,
              body.description, int(body.price * 100), body.certification_id, body.available)
    with connect(write=True) as db:
        if movie_id is None:
            movie_id = db.execute(
                """INSERT INTO movies(name,year,time,imdb,votes,meta_score,gross,description,price,
                   certification_id,available,uuid) VALUES (?,?,?,?,?,?,?,?,?,?,?,?) RETURNING id""",
                (*values, str(uuid4())),
            ).fetchone()[0]
        else:
            find_movie(db, movie_id)
            db.execute("""UPDATE movies SET name=?,year=?,time=?,imdb=?,votes=?,meta_score=?,gross=?,
                          description=?,price=?,certification_id=?,available=? WHERE id=?""", (*values, movie_id))
        assert movie_id is not None
        for table, ref in RELATIONS.items():
            db.execute(f"DELETE FROM movie_{table} WHERE movie_id=?", (movie_id,))
            db.executemany(f"INSERT INTO movie_{table}(movie_id,{ref}_id) VALUES (?,?)",
                           [(movie_id, ref_id) for ref_id in getattr(body, f"{ref}_ids")])
        return serialize_movie(db, find_movie(db, movie_id))


@router.post("/admin/movies", status_code=201)
def create_movie(body: Movie, _: Moderator):
    """Create a movie and associate it with catalog reference records."""
    return save_movie(body)


@router.put("/admin/movies/{movie_id}")
def update_movie(movie_id: int, body: Movie, _: Moderator):
    """Replace a movie and its genre and credit associations."""
    return save_movie(body, movie_id)


@router.delete("/admin/movies/{movie_id}", status_code=204)
def delete_movie(movie_id: int, _: Moderator, remove_from_carts: bool = False):
    """Delete a movie if it has never been purchased and confirm removal from carts."""
    with connect(write=True) as db:
        find_movie(db, movie_id)
        if db.execute(
            """SELECT 1 FROM order_items i JOIN orders o ON o.id=i.order_id WHERE i.movie_id=?
               AND (o.status IN ('paid','pending') OR EXISTS
               (SELECT 1 FROM payments p WHERE p.order_id=o.id AND p.status='refunded'))""",
            (movie_id,),
        ).fetchone():
            raise fail(409, "Movie belongs to a purchased or pending order")
        if not remove_from_carts and db.execute("SELECT 1 FROM cart_items WHERE movie_id=?", (movie_id,)).fetchone():
            raise fail(409, "Movie is in user carts. Confirm remove_from_carts to continue")
        db.execute("DELETE FROM movies WHERE id=?", (movie_id,))


@router.get("/admin/references/{table}")
def list_references(table: Reference, _: Moderator, db: DB):
    """List the reference records available for editing movies."""
    return [dict(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY name")]


@router.post("/admin/references/{table}", status_code=201)
def create_reference(table: Reference, body: ReferenceBody, _: Moderator):
    """Create a genre, star, director, or certification."""
    with connect(write=True) as db:
        return dict(db.execute(f"INSERT INTO {table}(name) VALUES (?) RETURNING *", (body.name,)).fetchone())


@router.put("/admin/references/{table}/{ref_id}")
def update_reference(table: Reference, ref_id: int, body: ReferenceBody, _: Moderator):
    """Rename a genre, star, director, or certification."""
    with connect(write=True) as db:
        return dict(found(db.execute(f"UPDATE {table} SET name=? WHERE id=? RETURNING *",
                                     (body.name, ref_id)).fetchone()))


@router.delete("/admin/references/{table}/{ref_id}", status_code=204)
def delete_reference(table: Reference, ref_id: int, _: Moderator):
    """Delete a reference record. In-use certifications are protected."""
    with connect(write=True) as db:
        if not db.execute(f"DELETE FROM {table} WHERE id=?", (ref_id,)).rowcount:
            raise fail(404, "Reference not found")
