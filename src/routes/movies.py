from typing import Annotated

from fastapi import APIRouter, Query

from src.database.session import DB
from src.schemas.movies import Comment, FilterQuery, Movie, Rating, Reaction, Reference, ReferenceBody
from src.security.token_manager import AuthUser, Moderator
from src.services import movies as service

router = APIRouter(tags=["Catalog"])


@router.get("/movies")
def movies(filters: FilterQuery, db: DB):
    """Browse, search, filter and sort the movie catalog."""
    return service.search(db, filters)


@router.get("/movies/{movie_id}")
def detail(movie_id: int, db: DB):
    """Get a movie, its credits and audience ratings."""
    return service.movie_detail(db, movie_id)


@router.get("/genres")
def genres(db: DB):
    """List genres and their movie counts."""
    return service.list_genres(db)


@router.get("/favorites")
def favorites(filters: FilterQuery, db: DB, user: AuthUser):
    """Apply catalog search, filters and sorting to personal favorites."""
    return service.search(db, filters, user.id)


@router.put("/favorites/{movie_id}", status_code=204)
def add_favorite(movie_id: int, user: AuthUser):
    """Save a movie to favorites."""
    service.add_favorite(user.id, movie_id)


@router.delete("/favorites/{movie_id}", status_code=204)
def remove_favorite(movie_id: int, user: AuthUser):
    """Remove a movie from favorites."""
    service.remove_favorite(user.id, movie_id)


@router.put("/movies/{movie_id}/reaction", status_code=204)
def react(movie_id: int, body: Reaction, user: AuthUser):
    """Like (+1), dislike (-1), or clear a reaction (null)."""
    service.set_review(user.id, movie_id, "reaction", body.value)


@router.put("/movies/{movie_id}/rating", status_code=204)
def rate(movie_id: int, body: Rating, user: AuthUser):
    """Set a personal score from 1 to 10, or clear it with null."""
    service.set_review(user.id, movie_id, "rating", body.value)


@router.get("/movies/{movie_id}/comments")
def comments(movie_id: int, db: DB, after_id: Annotated[int, Query(ge=0)] = 0):
    """Read up to 100 comments after the given ID."""
    return service.list_comments(db, movie_id, after_id)


@router.post("/movies/{movie_id}/comments", status_code=201)
def comment(movie_id: int, body: Comment, user: AuthUser):
    """Post a comment or reply and notify the parent comment's author."""
    return service.add_comment(user.id, movie_id, body)


@router.put("/comments/{comment_id}/like", status_code=204)
def like_comment(comment_id: int, user: AuthUser):
    """Like a comment once and notify its author."""
    service.like_comment(user.id, comment_id)


@router.get("/notifications")
def notifications(user: AuthUser, db: DB, before_id: Annotated[int | None, Query(gt=0)] = None):
    """Read personal notifications, newest first."""
    return service.list_notifications(db, user.id, before_id)


@router.put("/notifications/{notification_id}/read", status_code=204)
def read_notification(notification_id: int, user: AuthUser):
    """Mark a personal notification as read."""
    service.mark_notification_read(user.id, notification_id)


@router.post("/admin/movies", status_code=201)
def create_movie(body: Movie, _: Moderator):
    """Create a movie and associate it with catalog reference records."""
    return service.save_movie(body)


@router.put("/admin/movies/{movie_id}")
def update_movie(movie_id: int, body: Movie, _: Moderator):
    """Replace a movie and its genre and credit associations."""
    return service.save_movie(body, movie_id)


@router.delete("/admin/movies/{movie_id}", status_code=204)
def delete_movie(movie_id: int, _: Moderator, remove_from_carts: bool = False):
    """Delete a movie if it has never been purchased and confirm removal from carts."""
    service.delete_movie(movie_id, remove_from_carts)


@router.get("/admin/references/{table}")
def list_references(table: Reference, _: Moderator, db: DB):
    """List the reference records available for editing movies."""
    return service.list_references(db, table)


@router.post("/admin/references/{table}", status_code=201)
def create_reference(table: Reference, body: ReferenceBody, _: Moderator):
    """Create a genre, star, director, or certification."""
    return service.create_reference(table, body.name)


@router.put("/admin/references/{table}/{ref_id}")
def update_reference(table: Reference, ref_id: int, body: ReferenceBody, _: Moderator):
    """Rename a genre, star, director, or certification."""
    return service.update_reference(table, ref_id, body.name)


@router.delete("/admin/references/{table}/{ref_id}", status_code=204)
def delete_reference(table: Reference, ref_id: int, _: Moderator):
    """Delete a reference record. In-use certifications are protected."""
    service.delete_reference(table, ref_id)
