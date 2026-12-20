import re
from collections.abc import Iterable
from typing import Any, Literal
from uuid import uuid4

from sqlalchemy import ColumnElement, and_, case, delete, exists, func, or_, select
from sqlalchemy.orm import Session, selectinload

from src.config.http import fail, money
from src.database.models import (
    CartItem,
    Certification,
    Comment,
    CommentLike,
    Director,
    Favorite,
    Genre,
    Movie,
    Notification,
    Order,
    OrderItem,
    Payment,
    Review,
    Star,
    movie_directors,
    movie_genres,
    movie_stars,
)
from src.database.session import found, session_scope
from src.schemas.movies import Comment as CommentBody
from src.schemas.movies import Filters, Reference
from src.schemas.movies import Movie as MovieBody

MOVIE_FIELDS = ("id", "uuid", "name", "year", "time", "imdb", "votes", "meta_score", "gross",
                "description", "certification_id")
REFERENCES: dict[str, type[Genre] | type[Star] | type[Director] | type[Certification]] = {
    "genres": Genre, "stars": Star, "directors": Director, "certifications": Certification,
}
SORTS = {"price": Movie.price, "year": Movie.year, "popularity": Movie.votes,
         "imdb": Movie.imdb, "name": func.lower(Movie.name)}
WITH_CREDITS = (selectinload(Movie.genres), selectinload(Movie.stars), selectinload(Movie.directors))


def columns(obj: Any, fields: Iterable[str] | None = None) -> dict[str, Any]:
    names = fields if fields is not None else [column.key for column in obj.__table__.columns]
    return {name: getattr(obj, name) for name in names}


def movie_view(movie: Movie) -> dict[str, object]:
    """Serialize a movie whose relations were already loaded in batch (selectin)."""
    return {
        **columns(movie, MOVIE_FIELDS),
        "price": money(movie.price),
        "available": bool(movie.available),
        "genres": [{"id": genre.id, "name": genre.name} for genre in movie.genres],
        "stars": [{"id": star.id, "name": star.name} for star in movie.stars],
        "directors": [{"id": director.id, "name": director.name} for director in movie.directors],
    }


def movie_views(movies: Iterable[Movie]) -> list[dict[str, object]]:
    return [movie_view(movie) for movie in movies]


def get_movie(db: Session, movie_id: int) -> Movie:
    return found(db.get(Movie, movie_id), "Movie not found")


def search(db: Session, filters: Filters, user_id: int | None = None) -> dict[str, object]:
    conditions: list[ColumnElement[bool]] = []
    if user_id is not None:
        conditions.append(exists().where(Favorite.movie_id == Movie.id, Favorite.user_id == user_id))
    if filters.year is not None:
        conditions.append(Movie.year == filters.year)
    if filters.min_imdb is not None:
        conditions.append(Movie.imdb >= filters.min_imdb)
    if filters.genre_id is not None:
        conditions.append(exists().where(movie_genres.c.movie_id == Movie.id,
                                         movie_genres.c.genre_id == filters.genre_id))
    if filters.q:
        # ILIKE is portable: PostgreSQL runs ILIKE, SQLite runs lower(x) LIKE lower(y).
        pattern = "%" + re.sub(r"([\\%_])", r"\\\1", filters.q) + "%"

        def contains(column: Any) -> Any:
            return column.ilike(pattern, escape="\\")

        conditions.append(or_(
            contains(Movie.name), contains(Movie.description),
            exists().where(movie_stars.c.movie_id == Movie.id, movie_stars.c.star_id == Star.id,
                           contains(Star.name)),
            exists().where(movie_directors.c.movie_id == Movie.id, movie_directors.c.director_id == Director.id,
                           contains(Director.name)),
        ))
    where = and_(True, *conditions)
    total = db.scalar(select(func.count()).select_from(Movie).where(where))
    sort = SORTS[filters.sort]
    rows = db.scalars(
        select(Movie).options(*WITH_CREDITS).where(where)
        .order_by(sort.desc() if filters.descending else sort.asc(), Movie.id)
        .limit(filters.page_size).offset((filters.page - 1) * filters.page_size)
    )
    return {"total": total, "page": filters.page, "page_size": filters.page_size, "items": movie_views(rows)}


def movie_detail(db: Session, movie_id: int) -> dict[str, object]:
    result = movie_view(get_movie(db, movie_id))
    summary = db.execute(
        select(func.count(case((Review.reaction == 1, 1))).label("likes"),
               func.count(case((Review.reaction == -1, 1))).label("dislikes"),
               func.avg(Review.rating).label("average_rating"))
        .where(Review.movie_id == movie_id)
    ).one()
    return {**result, **summary._asdict()}


def list_genres(db: Session) -> list[dict[str, object]]:
    rows = db.execute(
        select(Genre.id, Genre.name, func.count(movie_genres.c.movie_id).label("movie_count"))
        .outerjoin(movie_genres, movie_genres.c.genre_id == Genre.id).group_by(Genre.id).order_by(Genre.name)
    )
    return [row._asdict() for row in rows]


def add_favorite(user_id: int, movie_id: int) -> None:
    with session_scope(write=True) as db:
        get_movie(db, movie_id)
        if db.get(Favorite, (user_id, movie_id)) is None:
            db.add(Favorite(user_id=user_id, movie_id=movie_id))


def remove_favorite(user_id: int, movie_id: int) -> None:
    with session_scope(write=True) as db:
        db.execute(delete(Favorite).where(Favorite.user_id == user_id, Favorite.movie_id == movie_id))


def set_review(user_id: int, movie_id: int, field: Literal["reaction", "rating"], value: int | None) -> None:
    with session_scope(write=True) as db:
        get_movie(db, movie_id)
        review = db.get(Review, (user_id, movie_id))
        if review is None:
            review = Review(user_id=user_id, movie_id=movie_id)
            db.add(review)
        setattr(review, field, value)


def list_comments(db: Session, movie_id: int, after_id: int) -> list[dict[str, object]]:
    get_movie(db, movie_id)
    likes = (select(func.count()).where(CommentLike.comment_id == Comment.id)
             .correlate(Comment).scalar_subquery().label("likes"))
    rows = db.execute(select(Comment, likes).where(Comment.movie_id == movie_id, Comment.id > after_id)
                      .order_by(Comment.id).limit(100))
    return [{**columns(comment), "likes": count} for comment, count in rows]


def add_comment(user_id: int, movie_id: int, body: CommentBody) -> dict[str, object]:
    with session_scope(write=True) as db:
        get_movie(db, movie_id)
        parent = None
        if body.parent_id is not None:
            parent = found(db.scalar(select(Comment).where(Comment.id == body.parent_id,
                                                          Comment.movie_id == movie_id)),
                           "Parent comment not found")
        comment = Comment(user_id=user_id, movie_id=movie_id, parent_id=body.parent_id, text=body.text)
        db.add(comment)
        db.flush()
        if parent and parent.user_id != user_id:
            db.add(Notification(user_id=parent.user_id, comment_id=comment.id, kind="reply"))
        db.refresh(comment)
        return columns(comment)


def like_comment(user_id: int, comment_id: int) -> None:
    with session_scope(write=True) as db:
        comment = found(db.get(Comment, comment_id))
        if db.get(CommentLike, (user_id, comment_id)) is not None:
            return
        db.add(CommentLike(user_id=user_id, comment_id=comment_id))
        if comment.user_id != user_id:
            db.add(Notification(user_id=comment.user_id, comment_id=comment_id, kind="like"))


def list_notifications(db: Session, user_id: int, before_id: int | None) -> list[dict[str, object]]:
    query = select(Notification).where(Notification.user_id == user_id)
    if before_id is not None:
        query = query.where(Notification.id < before_id)
    return [columns(row) for row in db.scalars(query.order_by(Notification.id.desc()).limit(100))]


def mark_notification_read(user_id: int, notification_id: int) -> None:
    with session_scope(write=True) as db:
        notification = db.scalar(select(Notification).where(Notification.id == notification_id,
                                                            Notification.user_id == user_id))
        found(notification, "Notification not found").is_read = True


def _references(db: Session, model: type[Genre] | type[Star] | type[Director], ids: set[int]) -> list[Any]:
    rows = list(db.scalars(select(model).where(model.id.in_(ids)))) if ids else []
    if len(rows) != len(ids):
        raise fail(409, "A reference does not exist or is still in use")
    return rows


def save_movie(body: MovieBody, movie_id: int | None = None) -> dict[str, object]:
    with session_scope(write=True) as db:
        if movie_id is None:
            movie = Movie(uuid=str(uuid4()))
            db.add(movie)
        else:
            movie = get_movie(db, movie_id)
        for field in ("name", "year", "time", "imdb", "votes", "meta_score", "gross", "description",
                      "certification_id", "available"):
            setattr(movie, field, getattr(body, field))
        movie.price = int(body.price * 100)
        movie.genres = _references(db, Genre, body.genre_ids)
        movie.stars = _references(db, Star, body.star_ids)
        movie.directors = _references(db, Director, body.director_ids)
        db.flush()
        return movie_view(movie)


def delete_movie(movie_id: int, remove_from_carts: bool) -> None:
    with session_scope(write=True) as db:
        get_movie(db, movie_id)
        refunded = exists().where(Payment.order_id == Order.id, Payment.status == "refunded")
        blocked = db.scalar(
            select(OrderItem.id).join(Order, Order.id == OrderItem.order_id)
            .where(OrderItem.movie_id == movie_id, or_(Order.status.in_(("paid", "pending")), refunded)).limit(1)
        )
        if blocked:
            raise fail(409, "Movie belongs to a purchased or pending order")
        in_cart = db.scalar(select(CartItem.id).where(CartItem.movie_id == movie_id).limit(1))
        if in_cart and not remove_from_carts:
            raise fail(409, "Movie is in user carts. Confirm remove_from_carts to continue")
        # Cart items, credits, favorites and reviews are removed by ON DELETE CASCADE.
        db.execute(delete(Movie).where(Movie.id == movie_id))


def list_references(db: Session, table: Reference) -> list[dict[str, object]]:
    model = REFERENCES[table]
    return [columns(row) for row in db.scalars(select(model).order_by(model.name))]


def create_reference(table: Reference, name: str) -> dict[str, object]:
    with session_scope(write=True) as db:
        row: Any = REFERENCES[table](name=name)
        db.add(row)
        db.flush()
        return columns(row)


def update_reference(table: Reference, ref_id: int, name: str) -> dict[str, object]:
    with session_scope(write=True) as db:
        row: Any = found(db.get(REFERENCES[table], ref_id))
        row.name = name
        db.flush()
        return columns(row)


def delete_reference(table: Reference, ref_id: int) -> None:
    model = REFERENCES[table]
    with session_scope(write=True) as db:
        # A bulk delete lets the database enforce foreign keys: in-use certifications are protected.
        if not db.execute(delete(model).where(model.id == ref_id)).rowcount:  # type: ignore[attr-defined]
            raise fail(404, "Reference not found")

