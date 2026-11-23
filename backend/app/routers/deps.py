"""认证依赖与通用依赖（替代原匿名身份机制）。

- 浏览议题与群体统计：无需登录；
- 参与（判断/辩论/评论/周报/历史/画像）：必须登录；
- 议题管理：必须管理员（首位注册用户自动成为管理员）。
"""

from __future__ import annotations

from fastapi import Depends, Header, HTTPException, status
from sqlalchemy.orm import Session as DBSession

from ..auth import user_from_token
from ..database import get_db
from ..models import User


def _token(x_auth_token: str = Header(default="")) -> str:
    return (x_auth_token or "").strip()


def optional_user(
    x_auth_token: str = Header(default=""),
    db: DBSession = Depends(get_db),
) -> User | None:
    """有令牌则返回用户，无令牌/无效令牌返回 None。"""
    return user_from_token(db, (x_auth_token or "").strip())


def require_user(
    x_auth_token: str = Header(default=""),
    db: DBSession = Depends(get_db),
) -> User:
    user = user_from_token(db, (x_auth_token or "").strip())
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="请先登录后再参与判断与辩论",
        )
    return user


def require_admin_user(user: User = Depends(require_user)) -> User:
    if not user.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="该功能仅管理员可见",
        )
    return user
