"""Authenticated transport for owned user-input interactions."""
from fastapi import APIRouter, Request

from jjkingcode.web.interactions import UserInteractions
from jjkingcode.web.interaction_protocol import InteractionResponse
from .context import owned_chat

router = APIRouter(tags=['interactions'])


@router.get('/api/interactions/{interaction_id}')
def read_interaction(interaction_id: str):
    return UserInteractions.read(interaction_id)


@router.post('/api/interactions/{interaction_id}/responses')
def respond_interaction(interaction_id: str, body: InteractionResponse, request: Request):
    interaction = UserInteractions.read(interaction_id)
    chat = owned_chat(interaction['session_id'], request)
    return chat.respond_interaction(interaction_id, body)
