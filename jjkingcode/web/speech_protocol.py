"""Independent, bounded contracts for opt-in live speech input."""
from __future__ import annotations

from typing import Annotated, Literal, Union

from pydantic import Field, TypeAdapter, model_validator

from jjkingcode.voice.streaming_asr import MAX_SECONDS, MAX_SEGMENT_CHARS
from .protocol import Identifier, PublicModel, RequestKey


SpeechTargetFingerprint = Annotated[str, Field(max_length=130, pattern=r"^[a-z0-9_]+\|[0-9a-f]{64}$")]


class SpeechStart(PublicModel):
    type: Literal["start"]
    version: Literal[1] = 1
    session_id: Identifier
    request_key: RequestKey
    csrf_token: str = Field(min_length=16, max_length=256)
    backend: Identifier
    cloud_consent: bool = False
    target_fingerprint: SpeechTargetFingerprint | None = None
    sample_rate: Literal[16000] = 16000
    channels: Literal[1] = 1
    format: Literal["pcm_s16le"] = "pcm_s16le"

    @model_validator(mode="before")
    @classmethod
    def explicit_consent(cls, value):
        if not isinstance(value, dict) or type(value.get("cloud_consent")) is not bool:
            raise ValueError("explicit boolean cloud consent is required")
        # Whether consent is required depends on the server's selected adapter,
        # not on a provider name embedded in the transport schema.
        if any(key in value and type(value[key]) is not int for key in ("version", "sample_rate", "channels")):
            raise ValueError("audio format fields must be integers")
        return value


class SpeechStop(PublicModel):
    type: Literal["stop"]
    speech_id: Identifier


class SpeechCancel(PublicModel):
    type: Literal["cancel"]
    speech_id: Identifier


SPEECH_COMMAND = TypeAdapter(Annotated[Union[SpeechStop, SpeechCancel], Field(discriminator="type")])
SPEECH_CLIENT_MESSAGE = TypeAdapter(Annotated[Union[SpeechStart, SpeechStop, SpeechCancel], Field(discriminator="type")])


class SpeechReady(PublicModel):
    type: Literal["ready"] = "ready"
    version: Literal[1] = 1
    session_id: Identifier
    speech_id: Identifier
    max_seconds: int = MAX_SECONDS
    sample_rate: Literal[16000] = 16000


class SpeechResult(PublicModel):
    type: Literal["result"] = "result"
    session_id: Identifier
    speech_id: Identifier
    segment_id: int = Field(ge=0)
    text: str = Field(max_length=MAX_SEGMENT_CHARS)
    final: bool


SpeechErrorCode = Literal[
    "not_configured", "target_confirmation_required", "not_supported", "quota_exceeded", "invalid_audio",
    "invalid_message", "provider_error", "backpressure", "timeout",
    "authentication_expired", "session_unavailable", "service_unavailable",
]


class SpeechError(PublicModel):
    type: Literal["error"] = "error"
    session_id: Identifier
    speech_id: Identifier
    code: SpeechErrorCode
    message: str = Field(max_length=300)


class SpeechEnd(PublicModel):
    type: Literal["end"] = "end"
    session_id: Identifier
    speech_id: Identifier
    reason: Literal["stopped", "cancelled", "completed", "failed"]


SPEECH_EVENT = TypeAdapter(Annotated[Union[SpeechReady, SpeechResult, SpeechError, SpeechEnd], Field(discriminator="type")])
