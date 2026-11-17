from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field


@dataclass
class RuntimeHealth:
    started: bool = False
    checks: list[Callable[[], Awaitable[bool]]] = field(default_factory=list)

    async def is_ready(self) -> bool:
        if not self.started:
            return False
        for check in self.checks:
            if not await check():
                return False
        return True
