from collections.abc import Generator
from typing import Annotated

from fastapi import Depends, Query, Request
from sqlalchemy.orm import Session


def get_session(request: Request) -> Generator[Session, None, None]:
    with request.app.state.session_factory() as session:
        yield session


SessionDep = Annotated[Session, Depends(get_session)]
# Every list endpoint returns at most 50 rows per page.
Limit = Annotated[int, Query(ge=1, le=50)]
Offset = Annotated[int, Query(ge=0)]


def limit_source_reads(request: Request, user) -> None:
    """Rate-limit the endpoints that verify and read a whole stored snapshot per call.

    Uses the same per-caller limiter as the other preview operations (signed-in user, else IP).
    """
    caller = (
        f"user:{user.id}" if user else f"ip:{request.client.host if request.client else 'unknown'}"
    )
    request.app.state.usage_service.preview_limiter.check(
        caller, "요청이 너무 많습니다. 잠시 뒤 다시 시도해 주세요."
    )
