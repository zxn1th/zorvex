"""Select a small, replaceable set of schemas from the session's allowed tools."""
from __future__ import annotations

from core.intelligence.skills import instructions, normalize, rank_tools, select
from . import schema


LOOKUP = {
    "name": "find_tools",
    "description": "Load another tool by exact name or task for the next call. Does not execute it.",
    "parameters": {"type": "OBJECT", "properties": {"query": {"type": "STRING"}},
                   "required": ["query"]},
}


class ToolMenu:
    """Routing changes what a model sees. It cannot expand the host's permissions."""

    def __init__(self, declarations, max_tools=None, max_chars=None):
        self.max_tools, self.max_chars = max_tools, max_chars
        self.catalog = {}
        self._keywords = {}
        self._costs = {}
        for decl in declarations:
            compact = schema.compact(decl) if max_tools or max_chars else decl
            name, description, _ = schema._parts(compact)
            if not name:
                continue
            self.catalog[name] = compact
            self._keywords[name] = set(normalize(description).split())
            self._costs[name] = schema.payload_size([compact])
        self.limited = bool((max_tools and len(self.catalog) > max_tools) or
                            (max_chars and sum(self._costs.values()) > max_chars))
        self.can_search = self.limited and LOOKUP["name"] not in self.catalog
        self._previous = []
        self.guidance = ""

    def choose(self, query: str, *, lookup=False):
        skills = select(query)
        ranked = rank_tools(query, self._keywords, skills)
        if not self.limited:
            visible = list(self.catalog.values())
        else:
            # Limits are ceilings. Avoid filling a small context with unrelated
            # tools just because there is room for more.
            preferred = ranked or self._previous or [n for n in ("skill_guide", "recall_memory", "web_search")
                                                    if n in self.catalog]
            visible = []
            used = 0

            def include(item, cost):
                nonlocal used
                if self.max_tools and len(visible) >= self.max_tools:
                    return False
                if self.max_chars and used + cost > self.max_chars:
                    return False
                visible.append(item)
                used += cost
                return True

            # The best match gets first claim, even under a one-tool limit.
            # Reserve discovery before less relevant schemas consume the rest.
            if ranked:
                first, *preferred = preferred
                include(self.catalog[first], self._costs[first])
            if self.can_search:
                include(LOOKUP, schema.payload_size([LOOKUP]))
            for name in preferred:
                if name in self.catalog:
                    include(self.catalog[name], self._costs[name])
            if ranked and not lookup:
                self._previous = ranked[:3]

        names = {schema._parts(d)[0] for d in visible}
        self.guidance = instructions(skills, names)
        if self.can_search and "find_tools" in names:
            hidden = sorted(self.catalog.keys() - names)
            self.guidance += ("\nFor a missing capability, call find_tools with its name, then call the "
                              "newly offered tool. Other session tools: " + ", ".join(hidden))
        return visible

    def search(self, args):
        """A lookup is local metadata. Never let it dispatch another call."""
        query = args.get("query") if isinstance(args, dict) else None
        if not isinstance(query, str) or not 1 <= len(query.strip()) <= 240 or set(args) != {"query"}:
            raise ValueError("Use one query of 1 to 240 characters.")
        query = query.strip()
        if query in self.catalog and self.max_chars and self._costs[query] > self.max_chars:
            raise ValueError("The requested schema exceeds the tool character limit. Increase it in provider settings.")
        return self.choose(query, lookup=True)
