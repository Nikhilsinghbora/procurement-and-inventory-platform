from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Notification, Permission, Role, User, role_permissions, user_roles


def users_with_permission(db: Session, permission: str) -> list[int]:
    return list(
        db.scalars(
            select(User.id)
            .join(user_roles, user_roles.c.user_id == User.id)
            .join(Role, Role.id == user_roles.c.role_id)
            .join(role_permissions, role_permissions.c.role_id == Role.id)
            .join(Permission, Permission.id == role_permissions.c.permission_id)
            .where(Permission.code == permission, User.is_active.is_(True))
            .distinct()
        )
    )


def notify(
    db: Session,
    user_ids: Iterable[int | None],
    *,
    kind: str,
    title: str,
    body: str | None = None,
    link: str | None = None,
    exclude: int | None = None,
) -> None:
    """Queue in-app notifications in the current transaction."""
    for uid in sorted({u for u in user_ids if u is not None and u != exclude}):
        db.add(Notification(user_id=uid, kind=kind, title=title, body=body, link=link))
