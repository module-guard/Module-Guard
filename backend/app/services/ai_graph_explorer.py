"""Bounded, read-only traversal of an already authorized scan graph."""

from collections import deque

from app.schemas.graph import GraphResponse


class GraphExplorer:
    def __init__(self, graph: GraphResponse, *, max_calls: int = 12, max_depth: int = 3):
        if max_calls < 1 or max_depth < 1:
            raise ValueError("limits must be positive")
        self._nodes = {node.id: node for node in graph.nodes if node.type != "UNRESOLVED"}
        self._edges = [
            edge
            for edge in graph.edges
            if edge.source in self._nodes and edge.target in self._nodes
        ]
        self.max_calls = max_calls
        self.max_depth = max_depth
        self.calls = 0

    def _charge(self):
        if self.calls >= self.max_calls:
            raise ValueError("tool call limit exceeded")
        self.calls += 1

    def get_resource(self, node_id: str) -> dict:
        self._charge()
        node = self._nodes.get(node_id)
        if node is None:
            raise ValueError("unknown resource")
        # Do not send metadata, expressions or source text, which may contain secrets.
        return node.model_dump(
            include={
                "id",
                "address",
                "type",
                "resource_type",
                "file_path",
                "line_start",
                "line_end",
            }
        )

    def get_neighbors(self, node_id: str, depth: int = 1, limit: int = 50) -> dict:
        self._charge()
        if node_id not in self._nodes or not 1 <= depth <= self.max_depth or not 1 <= limit <= 100:
            raise ValueError("invalid traversal request")
        queue = deque([(node_id, 0)])
        seen = {node_id}
        truncated = False
        while queue:
            current, distance = queue.popleft()
            if distance == depth:
                continue
            adjacent = sorted(
                {e.target for e in self._edges if e.source == current}
                | {e.source for e in self._edges if e.target == current}
            )
            for target in adjacent:
                if target not in seen:
                    if len(seen) >= limit:
                        truncated = True
                        continue
                    seen.add(target)
                    queue.append((target, distance + 1))
        edges = [
            {"source": e.source, "target": e.target, "type": e.type}
            for e in self._edges
            if e.source in seen and e.target in seen
        ]
        if len(edges) > 200:
            truncated = True
        return {
            "nodes": [
                {"id": n.id, "address": n.address, "type": n.type}
                for n in self._nodes.values()
                if n.id in seen
            ],
            "edges": edges[:200],
            "truncated": truncated,
        }
