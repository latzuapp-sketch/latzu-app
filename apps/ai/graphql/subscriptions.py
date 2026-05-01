"""GraphQL Subscription resolvers for the AI Service."""

from typing import AsyncGenerator, Optional

import strawberry

from core.auth import require_user
from apps.ai.graphql.mutations import SendMessageInput, StudyAgentInput
from apps.ai.graphql.types import ChatEventGQL
from apps.ai.models.chat import ChatEvent
from apps.ai.services import chat as chat_service


def _to_gql(event: ChatEvent) -> ChatEventGQL:
    return ChatEventGQL(
        event_type=event.event_type,
        tool_name=event.tool_name,
        args=event.args,
        result=event.result,
        status=event.status,
        reply=event.reply,
        session_id=event.session_id,
        sources=event.sources,
        quick_replies=event.quick_replies,
    )


@strawberry.type
class Subscription:
    @strawberry.subscription(
        description=(
            "Stream real-time events as the agent processes a message. "
            "Yields tool_start → tool_complete per tool call, then reply and done."
        )
    )
    async def chat_stream(
        self,
        input: SendMessageInput,
    ) -> AsyncGenerator[ChatEventGQL, None]:
        user_id: Optional[str] = None
        user_profile: Optional[dict] = None

        if input.user_profile:
            up = input.user_profile
            user_id = up.user_id or None
            user_profile = {
                "user_id": up.user_id,
                "name": up.name or "",
                "profile_type": up.profile_type or "",
                "experience": up.experience or "",
                "goals": up.goals or [],
                "interests": up.interests or [],
            }

        attachments = [
            {"type": a.type, "data": a.data, "mime_type": a.mime_type, "name": a.name}
            for a in input.attachments
        ] if input.attachments else None

        async for event in chat_service.stream_message(
            user_message=input.message,
            session_id=input.session_id,
            use_rag=input.use_rag,
            user_id=user_id,
            user_profile=user_profile,
            attachments=attachments,
            content_generation=input.content_generation,
        ):
            yield _to_gql(event)

    @strawberry.subscription(
        description=(
            "Stream real-time events from the Study Agent. "
            "Yields tool_start → tool_complete per tool call, then reply and done."
        )
    )
    async def study_agent_stream(
        self,
        input: StudyAgentInput,
        info: strawberry.types.Info,
    ) -> AsyncGenerator[ChatEventGQL, None]:
        from apps.ai.services.study_agent import stream_study_message

        current_user = require_user(info)
        user_id: str = current_user.user_id
        user_profile: Optional[dict] = None

        if input.user_profile:
            up = input.user_profile
            user_profile = {
                "user_id": user_id,
                "name": up.name or "",
                "profile_type": up.profile_type or "",
                "experience": up.experience or "",
                "goals": up.goals or [],
                "interests": up.interests or [],
            }

        async for event in stream_study_message(
            user_message=input.message,
            session_id=input.session_id,
            user_id=user_id,
            user_profile=user_profile,
        ):
            yield _to_gql(event)
