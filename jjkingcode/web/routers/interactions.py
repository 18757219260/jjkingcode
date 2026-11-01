"""Authenticated transport for owned user-input interactions."""
from fastapi import APIRouter, Depends, Request

from jjkingcode.web.interactions import UserInteractions
from jjkingcode.web.interaction_protocol import InteractionResponse
from jjkingcode.web.security import require_user
from .context import owned_chat

router = APIRouter(tags=['interactions'])


@router.get('/api/interactions/{interaction_id}')
def read_interaction(interaction_id: str, uid: int = Depends(require_user)):
    return UserInteractions.read(uid, interaction_id)


@router.post('/api/interactions/{interaction_id}/responses')
def respond_interaction(interaction_id: str, body: InteractionResponse, request: Request,
                        uid: int = Depends(require_user)):
    interaction = UserInteractions.read(uid, interaction_id)
    chat = owned_chat(interaction['session_id'], uid, request)
    return chat.respond_interaction(interaction_id, body)
