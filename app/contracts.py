"""Provider port shared by the runtime and model adapters."""

from dataclasses import dataclass, field
from typing import Protocol


@dataclass
class Completion:
    message: dict
    usage: dict = field(default_factory=dict)
    finish_reason: str | None = None


class ModelClient(Protocol):
    async def complete(self, messages: list[dict], tools: list[dict]) -> Completion: ...
