"""Reverse value-bearing references, never dependency ordering edges or runtime evaluation."""

import re

import hcl2
from lark import Tree

from app.analyzers.flow_classifiers import (
    FlowSinkClassifier,
    FlowSourceClassifier,
    is_sensitive_input,
)
from app.graphs.domain import DependencyEdge, DependencyGraph, EdgeType
from app.graphs.flow_domain import DataFlowResult, summarize_flows
from app.parsers.domain import EntityType, TerraformEntity, scope_address
from app.parsers.hcl import children, literal_string, source_text
from app.parsers.references import HCLReferenceExtractor


def _literal_collection(expression: str) -> list[tuple[str, object]] | None:
    """Read literal tuple/map structure without evaluating Terraform expressions."""
    text = "value = " + expression
    try:
        tree = hcl2.parses_to_tree(text)
        attr = children(children(tree, "body")[0], "attribute")[0]
        value = next(c for c in reversed(attr.children) if isinstance(c, Tree))

        def read(node: Tree, depth: int = 0) -> object:
            if depth > 8:
                raise ValueError("collection nesting limit")
            if node.data == "expr_term" and len(node.children) == 1:
                child = node.children[0]
                if isinstance(child, Tree):
                    return read(child, depth + 1)
            if node.data == "object":
                result = {}
                for entry in children(node, "object_elem"):
                    key_node = children(entry, "object_elem_key")[0]
                    raw = source_text(key_node, text)
                    key = literal_string(raw)
                    if key is None and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", raw):
                        key = raw
                    if key is None or key in result:
                        raise ValueError("nonliteral or duplicate object key")
                    entry_value = next(
                        c
                        for c in reversed(entry.children)
                        if isinstance(c, Tree) and c.data != "object_elem_key"
                    )
                    result[key] = read(entry_value, depth + 1)
                return result
            if node.data == "tuple":
                return [read(item, depth + 1) for item in children(node, "expr_term")]
            return source_text(node, text)

        collection = read(value)
        if isinstance(collection, list):
            return [(str(i), item) for i, item in enumerate(collection)]
        if isinstance(collection, dict):
            return sorted(collection.items())
    except (ValueError, IndexError, StopIteration, TypeError):
        return None
    except Exception:
        # Syntax unsupported by the parser is always treated as unresolved.
        return None
    return None


def _singleton_identity_for(expression: str) -> bool:
    """A one-element identity comprehension has no ambiguous iterator projection."""
    return bool(
        re.fullmatch(
            r"\[\s*for\s+([A-Za-z_][A-Za-z0-9_-]*)\s+in\s+"
            r"\[\s*var\.[A-Za-z_][A-Za-z0-9_-]*\s*\]\s*:\s*\1\s*\]",
            expression,
        )
    )


def _aggregate_iterator_source(expression: str) -> tuple[str, bool] | None:
    """Recognize only a single collection or its null-guarded form; never evaluate it."""
    name = r"(?:var|local)\.[A-Za-z_][A-Za-z0-9_-]*"
    text = expression.strip()
    if re.fullmatch(name, text):
        return text, False
    match = re.fullmatch(
        rf"({name})\s*!=\s*null\s*\?\s*(?:\[\s*\1\s*\]|\1)\s*:\s*\[\s*\]",
        text,
    )
    if match:
        return match.group(1), True
    match = re.fullmatch(
        rf"({name})\s*==\s*null\s*\?\s*\[\s*\]\s*:\s*(?:\[\s*\1\s*\]|\1)",
        text,
    )
    return (match.group(1), True) if match else None


def _aggregate_iterator_field(expression: str, iterator: str) -> tuple[str | None, bool] | None:
    """Accept simple value projections and lookup with a literal key and fallback."""
    ident = re.escape(iterator)
    text = expression.strip()
    match = re.fullmatch(ident + r"\.value((?:\.[A-Za-z_][A-Za-z0-9_-]*)*)", text)
    if match:
        return match.group(1).lstrip(".") or None, False
    match = re.fullmatch(
        r"lookup\(\s*" + ident + r'\.value\s*,\s*("[^"\\]*")\s*,\s*(.*?)\s*\)',
        text,
    )
    if match:
        key = literal_string(match.group(1))
        fallback = match.group(2).strip()
        if key and (
            literal_string(fallback) is not None
            or re.fullmatch(r"(?:true|false|null|-?\d+(?:\.\d+)?)", fallback)
        ):
            return key, True
    return None


class DataFlowGraphBuilder:
    def __init__(self, max_edges: int = 100000):
        self.max_edges = max_edges
        self.sources = FlowSourceClassifier()
        self.sinks = FlowSinkClassifier()

    def build(self, graph: DependencyGraph) -> DataFlowResult:
        by_address = {e.address: e for e in graph.nodes}
        by_id = {e.id: e for e in graph.nodes}
        # These indexes preserve separate instances of the same physical local directory.
        variables = {
            (tuple(e.metadata.get("module_path", [])), e.name): e
            for e in graph.nodes
            if e.entity_type == EntityType.VARIABLE
        }
        outputs = {
            (tuple(e.metadata.get("module_path", [])), e.name): e
            for e in graph.nodes
            if e.entity_type == EntityType.OUTPUT
        }
        references: dict = {}
        # Use the complete extraction stream: dependency-edge dedup can collapse two
        # different outputs of one module in a single conditional expression.
        value_types = {
            EdgeType.READS_VARIABLE,
            EdgeType.READS_LOCAL,
            EdgeType.READS_DATA,
            EdgeType.CONSUMES_MODULE_OUTPUT,
            EdgeType.RESOURCE_DEPENDS_ON,
        }
        if graph.references:
            for ref in graph.references:
                if ref.reference_type not in value_types:
                    continue
                consumer = by_address[ref.source_address]
                references.setdefault(consumer.id, []).append(
                    DependencyEdge(
                        source_entity_id=consumer.id,
                        target_address=ref.target_address,
                        edge_type=ref.reference_type,
                        expression=ref.expression,
                        attribute_name=ref.attribute_path,
                        metadata={
                            "target_attribute": ref.target_attribute,
                            "traversal": ref.traversal,
                        },
                    )
                )
        else:
            for edge in graph.edges:
                if edge.edge_type in value_types:
                    references.setdefault(edge.source_entity_id, []).append(edge)
        result = DataFlowResult()
        seen = set()
        facts_cache: dict[tuple, dict] = {}
        limit_reported = False

        def endpoint(
            entity: TerraformEntity | None,
            address: str,
            attribute: str | None,
            *,
            external: bool = False,
            reason: str | None = None,
            boundary: TerraformEntity | None = None,
            module_path: list[str] | None = None,
        ) -> dict:
            boundary = boundary or (
                entity if entity and entity.entity_type == EntityType.MODULE else None
            )
            return {
                "address": address,
                "entity_id": str(entity.id) if entity else None,
                "entity_address": entity.address if entity else None,
                "entity_type": str(entity.entity_type) if entity else "UNRESOLVED",
                "attribute_path": attribute,
                "resolved": entity is not None and reason is None,
                "external": external,
                "opaque": external,
                "reason": reason,
                "module_path": module_path
                if module_path is not None
                else (entity.metadata.get("module_path", []) if entity else []),
                "boundary_entity_id": str(boundary.id) if boundary else None,
                "boundary_address": boundary.address if boundary else None,
                "module_source": boundary.metadata.get("source") if boundary else None,
                "module_source_type": boundary.metadata.get("source_type") if boundary else None,
                "module_expansion": boundary.metadata.get("expansion") if boundary else None,
                "file_path": entity.file_path if entity else None,
                "line_start": entity.line_start if entity else None,
                "line_end": entity.line_end if entity else None,
                "source_category": str(self.sources.classify(entity)),
                "sink_category": self.sinks.classify(entity, attribute),
                "sensitive_input": is_sensitive_input(entity),
            }

        def emit(
            source: dict,
            target: dict,
            kind: str,
            expression: str | None,
            attribute: str | None,
            extra: dict | None = None,
        ) -> None:
            nonlocal limit_reported
            key = (source["address"], target["address"], kind, expression, attribute)
            if key in seen:
                return
            if len(result.edges) >= self.max_edges:
                if not limit_reported:
                    result.diagnostics.append(
                        {
                            "code": "FLOW_EDGE_LIMIT",
                            "level": "warning",
                            "message": "Data flow edge limit reached.",
                        }
                    )
                    limit_reported = True
                return
            seen.add(key)
            result.edges.append(
                DependencyEdge(
                    source_entity_id=source["entity_id"],
                    target_entity_id=target["entity_id"],
                    target_address=target["address"],
                    edge_type=kind,
                    expression=expression,
                    attribute_name=attribute,
                    metadata={
                        "graph_kind": "data_flow",
                        "flow_schema_version": 1,
                        "source": source,
                        "target": target,
                        "source_address": source["address"],
                        "target_address": target["address"],
                        "resolved": source["resolved"] and target["resolved"],
                        "opaque": source["opaque"] or target["opaque"],
                        "external": source["external"] or target["external"],
                        "cross_module": source["module_path"] != target["module_path"]
                        or kind in {"PASSES_TO_MODULE_INPUT", "RETURNS_FROM_MODULE_OUTPUT"},
                        "source_category": source["source_category"],
                        "sink_category": target["sink_category"],
                        **(extra or {}),
                    },
                )
            )

        # Output declaration -> public module output alias, even when its value is literal.
        for (scope, name), output in outputs.items():
            if not scope:
                continue
            module = by_address.get(scope_address(list(scope)))
            if module:
                emit(
                    endpoint(output, output.address, None),
                    endpoint(module, module.address + "." + name, name),
                    "RETURNS_FROM_MODULE_OUTPUT",
                    None,
                    None,
                )

        for consumer_id, refs in references.items():
            consumer = by_id[consumer_id]
            for reference in refs:
                attribute = reference.attribute_name or ""
                kind = consumer.entity_type
                target_entity = consumer
                target_attribute: str | None = attribute
                target_reason = None
                external_target = False
                # Configuration ordering, provider binding and meta arguments are not value sinks.
                if attribute.split(".", 1)[0].split("[", 1)[0] in {
                    "depends_on",
                    "provider",
                    "providers",
                    "count",
                    "for_each",
                    "lifecycle",
                }:
                    continue
                if kind in {EntityType.LOCAL, EntityType.OUTPUT} and attribute == "value":
                    target_address = consumer.address
                    target_attribute = None
                    edge_type = (
                        "PROPAGATES_THROUGH_LOCAL"
                        if kind == EntityType.LOCAL
                        else "PASSES_TO_OUTPUT"
                    )
                elif kind in {EntityType.RESOURCE, EntityType.DATA}:
                    if attribute.startswith("dynamic["):
                        # Retain other supported expressions, but do not invent a dynamic instance.
                        continue
                    target_attribute = re.sub(r"\[\d+\]", "", attribute)
                    target_address = consumer.address + "." + target_attribute
                    edge_type = (
                        "SINKS_TO_RESOURCE_ATTRIBUTE" if kind == EntityType.RESOURCE else "FLOWS_TO"
                    )
                elif kind == EntityType.MODULE and attribute not in {"source", "version"}:
                    scope = (*consumer.metadata.get("module_path", []), consumer.name)
                    target_entity = variables.get((scope, attribute))
                    external_target = consumer.metadata.get("source_type") in {
                        "REGISTRY",
                        "GIT",
                        "GITHUB",
                        "HTTP",
                    }
                    target_address = consumer.address + ".var." + attribute
                    if target_entity is None:
                        target_reason = (
                            "external_module" if external_target else "unresolved_module_input"
                        )
                    target_attribute = None
                    edge_type = "PASSES_TO_MODULE_INPUT"
                else:
                    continue
                source_entity = by_address.get(reference.target_address)
                source_attribute = reference.metadata.get("target_attribute")
                source_address = reference.target_address
                reason = "undeclared_reference" if source_entity is None else None
                external = False
                if source_entity and source_entity.entity_type == EntityType.MODULE:
                    # Collections of outputs are conservatively represented at output-name granularity.
                    source_attribute = (source_attribute or "").split(".")[0] or None
                    external = source_entity.metadata.get("source_type") in {
                        "REGISTRY",
                        "GITHUB",
                        "GIT",
                        "HTTP",
                    }
                    child_scope = (
                        *source_entity.metadata.get("module_path", []),
                        source_entity.name,
                    )
                    if external:
                        reason = "external_module"
                    elif (child_scope, source_attribute) not in outputs:
                        reason = "unresolved_module_output"
                elif source_entity and source_entity.entity_type in {
                    EntityType.LOCAL,
                    EntityType.VARIABLE,
                }:
                    # Object fields aggregate at value nodes, avoiding false precision and broken paths.
                    source_attribute = None
                if source_attribute:
                    source_address += "." + source_attribute
                expression = reference.expression or ""
                fact_key = (
                    expression,
                    source_entity.id if source_entity else None,
                    source_attribute,
                )
                if fact_key not in facts_cache:
                    facts_cache[fact_key] = self.expression_facts(expression)
                    if (
                        _singleton_identity_for(expression)
                        and source_entity is not None
                        and source_entity.entity_type == EntityType.VARIABLE
                        and source_attribute is None
                    ):
                        facts_cache[fact_key]["collection_iteration"] = False
                emit(
                    endpoint(
                        source_entity,
                        source_address,
                        source_attribute,
                        external=external,
                        reason=reason,
                        module_path=consumer.metadata.get("module_path", [])
                        if source_entity is None
                        else None,
                    ),
                    endpoint(
                        target_entity,
                        target_address,
                        target_attribute,
                        external=external_target,
                        reason=target_reason,
                        boundary=consumer if kind == EntityType.MODULE else None,
                        module_path=list(scope) if kind == EntityType.MODULE else None,
                    ),
                    edge_type,
                    reference.expression,
                    attribute,
                    {
                        **facts_cache[fact_key],
                        "traversal": reference.metadata.get("traversal"),
                        "referenced_attribute": reference.metadata.get("target_attribute"),
                        "potential": True,
                        "object_precision": "aggregate",
                    },
                )
        extractor = HCLReferenceExtractor()
        consumed_attributes = {
            (ref.target_address, ref.target_attribute.split(".", 1)[0])
            for ref in graph.references
            if ref.target_attribute
        }
        if not graph.references:
            consumed_attributes.update(
                (edge.target_address, edge.metadata["target_attribute"].split(".", 1)[0])
                for edge in graph.edges
                if isinstance(edge.metadata.get("target_attribute"), str)
                and edge.metadata["target_attribute"]
            )
        for entity in graph.nodes:
            if (
                entity.entity_type in {EntityType.RESOURCE, EntityType.DATA, EntityType.MODULE}
                and "for_each" in entity.attributes
            ):
                result.diagnostics.append(
                    {
                        "code": "RESOURCE_ITERATOR_FLOW_UNRESOLVED",
                        "level": "warning",
                        "file_path": entity.file_path,
                        "line": entity.line_start,
                        "message": "Resource or module for_each iterator flows are not expanded.",
                    }
                )
            scopes = entity.metadata.get("attribute_scopes") or {}
            blocks = entity.metadata.get("dynamic_blocks") or {}
            if not scopes:
                continue
            pending = []
            supported = (
                bool(blocks)
                and len(set(blocks.values())) == len(blocks)
                and entity.entity_type in {EntityType.RESOURCE, EntityType.DATA}
            )
            if any((entity.address, label) in consumed_attributes for label in blocks.values()):
                # Consumers use normalized attribute paths; connecting them to a
                # specific dynamic instance would invent an index correspondence.
                supported = False
            covered = set()
            # Nested scopes, unknown block metadata and complex expressions remain partial.
            for prefix, label in blocks.items():
                if not supported or not re.fullmatch(r"dynamic\[\d+\]\.", prefix):
                    supported = False
                    break
                collection = _literal_collection(entity.attributes.get(prefix + "for_each", ""))
                content_prefix = prefix + "content[0]."
                if any(
                    key.startswith(prefix)
                    and key not in {prefix + "for_each", prefix + "iterator"}
                    and not key.startswith(content_prefix)
                    for key in entity.attributes
                ):
                    supported = False
                    break
                fields = {
                    k: v for k, v in entity.attributes.items() if k.startswith(content_prefix)
                }
                covered.update(fields)
                if collection is None or len(collection) > 128 or not fields:
                    supported = False
                    break
                iterator = entity.attributes.get(prefix + "iterator", label).strip()
                if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", iterator):
                    supported = False
                    break
                for attribute, expression in fields.items():
                    if (
                        scopes.get(attribute) != [iterator]
                        or "." in attribute[len(content_prefix) :]
                    ):
                        supported = False
                        break
                    expression = expression.strip()
                    match = re.fullmatch(
                        re.escape(iterator) + r"\.(key|value)((?:\.[A-Za-z_][A-Za-z0-9_-]*)*)",
                        expression,
                    )
                    for index, (key, item) in enumerate(collection):
                        value = item
                        if match:
                            if match.group(1) == "key":
                                if match.group(2):
                                    supported = False
                                continue  # literal collection keys have no incoming data flow
                            for part in filter(None, match.group(2).split(".")):
                                if not isinstance(value, dict) or part not in value:
                                    supported = False
                                    break
                                value = value[part]
                        else:
                            value = expression
                        if not supported or not isinstance(value, str):
                            supported = False
                            break
                        if literal_string(value) is not None or re.fullmatch(
                            r"(?:true|false|null|-?\d+(?:\.\d+)?)", value
                        ):
                            continue
                        if not re.fullmatch(
                            r"[A-Za-z_][A-Za-z0-9_-]*(?:\.[A-Za-z_][A-Za-z0-9_-]*)+", value
                        ):
                            supported = False
                            break
                        refs = extractor.extract(
                            entity.address,
                            value,
                            attribute,
                            entity.metadata.get("module_path", []),
                        )
                        if len(refs) != 1 or refs[0].target_address not in by_address:
                            supported = False
                            break
                        source = by_address[refs[0].target_address]
                        if source.entity_type not in {
                            EntityType.VARIABLE,
                            EntityType.RESOURCE,
                            EntityType.DATA,
                        } or (
                            source.entity_type == EntityType.VARIABLE and refs[0].target_attribute
                        ):
                            supported = False
                            break
                        target_attr = label + "." + attribute[len(content_prefix) :]
                        target_address = (
                            entity.address
                            + f".{label}[{index}]."
                            + attribute[len(content_prefix) :]
                        )
                        pending.append(
                            (source, refs[0], target_attr, target_address, expression, key)
                        )
                    if not supported:
                        break
                if not supported:
                    break
            supported = supported and set(scopes) == covered
            if supported:
                for source, ref, target_attr, target_address, expression, key in pending:
                    source_attr = ref.target_attribute
                    emit(
                        endpoint(
                            source,
                            source.address + ("." + source_attr if source_attr else ""),
                            source_attr,
                        ),
                        endpoint(entity, target_address, target_attr),
                        "SINKS_TO_RESOURCE_ATTRIBUTE"
                        if entity.entity_type == EntityType.RESOURCE
                        else "FLOWS_TO",
                        expression,
                        target_attr,
                        {
                            "traversal": ref.traversal,
                            "referenced_attribute": source_attr,
                            "potential": True,
                            "object_precision": "instance",
                            "iterator_key": key,
                        },
                    )
            else:
                # Unknown cardinality is never expanded. Add only proven aggregate
                # projections and retain the incomplete-analysis diagnostic below.
                if entity.entity_type in {EntityType.RESOURCE, EntityType.DATA}:
                    for prefix, label in blocks.items():
                        if not re.fullmatch(r"dynamic\[\d+\]\.", prefix):
                            continue
                        source_spec = _aggregate_iterator_source(
                            entity.attributes.get(prefix + "for_each", "")
                        )
                        if source_spec is None:
                            continue
                        source_expression, guarded = source_spec
                        refs = extractor.extract(
                            entity.address,
                            source_expression,
                            prefix + "for_each",
                            entity.metadata.get("module_path", []),
                        )
                        if len(refs) != 1:
                            continue
                        source = by_address.get(refs[0].target_address)
                        if source is None or source.entity_type not in {
                            EntityType.VARIABLE,
                            EntityType.LOCAL,
                        }:
                            continue
                        iterator = entity.attributes.get(prefix + "iterator", label).strip()
                        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", iterator):
                            continue
                        content_prefix = prefix + "content[0]."
                        for attribute, expression in entity.attributes.items():
                            if (
                                not attribute.startswith(content_prefix)
                                or "." in attribute[len(content_prefix) :]
                                or scopes.get(attribute) != [iterator]
                            ):
                                continue
                            projection = _aggregate_iterator_field(expression, iterator)
                            if projection is None:
                                continue
                            field, fallback = projection
                            target_attr = label + "." + attribute[len(content_prefix) :]
                            emit(
                                endpoint(source, source.address, None),
                                endpoint(entity, entity.address + "." + target_attr, target_attr),
                                "SINKS_TO_RESOURCE_ATTRIBUTE"
                                if entity.entity_type == EntityType.RESOURCE
                                else "FLOWS_TO",
                                expression,
                                target_attr,
                                {
                                    "collection_iteration": True,
                                    "conditional": guarded or fallback,
                                    "referenced_attribute": field,
                                    "iterator_projection": field,
                                    "object_precision": "aggregate",
                                    "potential": True,
                                },
                            )
                result.diagnostics.append(
                    {
                        "code": "DYNAMIC_ITERATOR_FLOW_UNRESOLVED",
                        "level": "warning",
                        "file_path": entity.file_path,
                        "line": entity.line_start,
                        "message": "Dynamic iterator instance flows are not expanded.",
                    }
                )
        if any(f.get("collection_iteration") for f in facts_cache.values()):
            result.diagnostics.append(
                {
                    "code": "COLLECTION_FLOW_AGGREGATED",
                    "level": "warning",
                    "message": "Loop flows use collection references; iterator field projection is not evaluated.",
                }
            )
        result.summary = summarize_flows(result.edges)
        return result

    @staticmethod
    def expression_facts(expression: str) -> dict:
        try:
            text = "value = " + expression
            tree = hcl2.parses_to_tree(text)
            functions = set()
            for node in tree.find_data("function_call"):
                identifiers = children(node, "identifier")
                if identifiers:
                    functions.add(source_text(identifiers[0], text))
            return {
                "transformations": sorted(functions),
                "conditional": any(tree.find_data("conditional")),
                "collection_iteration": any(tree.find_data("for_tuple_expr"))
                or any(tree.find_data("for_object_expr")),
            }
        except Exception:
            return {"expression_facts_unavailable": True}
