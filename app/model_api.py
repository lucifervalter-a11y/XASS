"""Authenticated access to an operator-provisioned text chat provider."""
import asyncio
import hashlib
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import Field, model_validator

from app.continuity_api import Payload, private, read_json
from app.db import get_session
from app.services.model_gateway import Gateway, PLATFORMS, ProviderError


class Turn(Payload):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=16000)


class Chat(Payload):
    provider: Literal["ollama", "hermes"]
    model: str = Field(min_length=1, max_length=150)
    messages: list[Turn] = Field(min_length=1, max_length=11)

    def binding(self):
        return dict(provider=self.provider, model=self.model, messages=[
            {"role": turn.role, "sha256": hashlib.sha256(turn.content.encode()).hexdigest()}
            for turn in self.messages
        ])

    @model_validator(mode="after")
    def dialogue(self):
        if len(self.messages) % 2 == 0:
            raise ValueError
        if sum(len(t.content) for t in self.messages) > 24000:
            raise ValueError
        for i, t in enumerate(self.messages):
            if t.role != ("assistant" if i % 2 else "user") or not t.content.strip():
                raise ValueError
        return self


def build_router(settings, require_owner, require_action_proof, *, gateway=None):
    router = APIRouter(prefix="/api/mini/models")
    service = gateway or Gateway(settings)

    @router.get("")
    async def catalog(owner=Depends(require_owner)):
        rows = await asyncio.gather(*(service.describe(provider) for provider in PLATFORMS))
        return private({"providers": rows})

    @router.post("/chat")
    async def chat(request: Request, owner=Depends(require_owner), session=Depends(get_session),
                   x_telegram_init_data: str | None = Header(default=None),
                   x_xass_action_proof: str | None = Header(default=None)):
        payload = await read_json(request, Chat, 110000)
        try:
            async with service.slot(owner.user_id):
                service.config(payload.provider)
                await require_action_proof(
                    session=session, user=owner, telegram_init_data=x_telegram_init_data or "",
                    action_proof=x_xass_action_proof or "", purpose="xass-ai:dialogue",
                    binding=payload.binding(),
                )
                text = await service.chat(payload.provider, payload.model,
                                          [msg.model_dump() for msg in payload.messages])
        except ProviderError as error:
            raise HTTPException(error.status, error.note) from None
        return private(dict(content=text, provider=payload.provider, model=payload.model))

    return router
