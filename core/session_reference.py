"""Internal durable session reference; never accepted as a JSON credential."""
from dataclasses import dataclass

@dataclass(frozen=True)
class SessionReference:
    digest: str
