from dataclasses import dataclass


@dataclass
class RuntimeHealth:
    started: bool = False

    async def is_ready(self) -> bool:
        return self.started
