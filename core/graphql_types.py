"""Shared Strawberry GraphQL types used by multiple services."""

import strawberry


@strawberry.type
class DeleteResult:
    success: bool
    message: str = ""
