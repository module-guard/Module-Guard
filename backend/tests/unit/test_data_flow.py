import pytest
from conftest import FIXTURES

from app.analyzers.data_flow import DataFlowAnalyzer
from app.analyzers.flow_classifiers import (
    DEFAULT_SINK_RULES,
    FlowSinkClassifier,
    FlowSourceClassifier,
    SensitiveSinkRule,
)
from app.graphs.builder import DependencyGraphBuilder
from app.graphs.flow_builder import DataFlowGraphBuilder
from app.parsers.domain import EntityType, TerraformEntity
from app.parsers.hcl import HCLTerraformParser


def analyze(name):
    return DataFlowAnalyzer().analyze(FIXTURES / "data_flow" / name)


def pairs(result):
    return {(e.metadata["source_address"], e.target_address, e.edge_type) for e in result.edges}


def test_basic_flow_direction_and_transformations():
    result = analyze("basic")
    assert pairs(result) == {
        ("var.bootstrap", "local.encoded", "PROPAGATES_THROUGH_LOCAL"),
        ("local.encoded", "aws_instance.web.user_data", "SINKS_TO_RESOURCE_ATTRIBUTE"),
    }
    edge = result.edges[0]
    assert edge.metadata["transformations"] == ["base64encode"]
    assert edge.metadata["source"]["file_path"] == "main.tf"
    assert edge.metadata["source"]["line_start"] == 1
    assert result.edges[1].metadata["sink_category"] == "CODE_EXECUTION"


@pytest.mark.parametrize(
    ("fixture", "source", "target"),
    [
        ("local_chain", "local.first", "local.second"),
        ("module_input", "local.encoded", "module.compute.var.user_data"),
        (
            "module_input",
            "module.compute.var.user_data",
            "module.compute.aws_instance.web.user_data",
        ),
        (
            "module_output",
            "module.compute.aws_instance.web.id",
            "module.compute.output.instance_id",
        ),
        ("module_output", "module.compute.output.instance_id", "module.compute.instance_id"),
        ("module_output", "module.compute.instance_id", "aws_eip.ip.instance"),
        ("module_output", "module.compute.instance_id", "output.alias"),
        ("nested_module", "module.a.var.input", "module.a.module.b.var.input"),
        (
            "nested_module",
            "module.a.module.b.var.input",
            "module.a.module.b.aws_instance.web.user_data",
        ),
        ("data_source", "data.aws_ssm_parameter.secret.value", "aws_instance.web.user_data"),
        (
            "resource_reference",
            "aws_security_group.web.id",
            "aws_instance.web.vpc_security_group_ids",
        ),
    ],
)
def test_value_edges(fixture, source, target):
    assert any(s == source and t == target for s, t, _ in pairs(analyze(fixture)))


def test_conditional_and_collection():
    result = analyze("conditional")
    edges = [e for e in result.edges if e.target_address == "local.subnet"]
    assert len(edges) == 3
    assert all(e.metadata["conditional"] for e in edges)
    collection = [e for e in result.edges if e.target_address == "local.subnets"]
    assert len(collection) == 1
    assert collection[0].metadata["source_address"] == "module.vpc.private_subnets"
    assert collection[0].metadata["traversal"].endswith("[0]")


def test_external_boundary():
    result = analyze("external_module")
    assert result.summary.flows == result.summary.opaque_external_flows == 2
    assert result.summary.unresolved_flows == 2
    for edge in result.edges:
        assert edge.metadata["external"] and edge.metadata["opaque"]
        assert not edge.metadata["resolved"]
    output = next(e for e in result.edges if e.edge_type == "SINKS_TO_RESOURCE_ATTRIBUTE")
    assert output.metadata["source"]["source_category"] == "MODULE_OUTPUT"
    assert output.metadata["source"]["reason"] == "external_module"


def analyze_text(tmp_path, text):
    (tmp_path / "main.tf").write_text(text)
    return DataFlowAnalyzer().analyze(tmp_path)


def test_unresolved_source_has_no_fake_owner(tmp_path):
    result = analyze_text(tmp_path, 'resource "aws_instance" "web" { user_data = var.missing }')
    assert len(result.edges) == 1
    assert result.edges[0].source_entity_id is None
    assert result.edges[0].metadata["source_address"] == "var.missing"
    assert result.summary.unresolved_flows == 1


def test_object_aggregate_preserves_path(tmp_path):
    result = analyze_text(
        tmp_path,
        """variable "region" {}
variable "name" {}
locals { config = { region = var.region, name = var.name } }
resource "aws_instance" "web" { user_data = local.config.name }
""",
    )
    assert len(result.edges) == 3
    last = result.edges[-1]
    assert last.metadata["source_address"] == "local.config"
    assert last.metadata["referenced_attribute"] == "name"
    assert last.metadata["object_precision"] == "aggregate"


def test_for_expression_conservative_and_diagnostic(tmp_path):
    result = analyze_text(
        tmp_path,
        """resource "aws_subnet" "example" {}
locals { ids = [for subnet in aws_subnet.example : subnet.id] }
""",
    )
    assert any(s == "aws_subnet.example" and t == "local.ids" for s, t, _ in pairs(result))
    assert any(d["code"] == "COLLECTION_FLOW_AGGREGATED" for d in result.diagnostics)
    assert not any("subnet.id" == s for s, _, _ in pairs(result))


def test_no_literals_meta_arguments_or_dependency_direction(tmp_path):
    result = analyze_text(
        tmp_path,
        """variable "x" {}
locals { literal = "var.fake" }
resource "aws_instance" "web" {
 user_data = unknown_function(var.x)
 depends_on = [aws_instance.other]
 count = var.x
}
resource "aws_instance" "other" {}
""",
    )
    assert len(result.edges) == 1
    assert result.edges[0].metadata["transformations"] == ["unknown_function"]


def test_cycle_does_not_recurse_in_builder(tmp_path):
    result = analyze_text(tmp_path, "locals { a = local.b\n b = local.a }")
    assert len(result.edges) == 2


def test_flow_limit():
    parsed = HCLTerraformParser().parse_directory(FIXTURES / "data_flow/module_input")
    result = DataFlowGraphBuilder(max_edges=1).build(DependencyGraphBuilder().build(parsed))
    assert len(result.edges) == 1
    assert [d["code"] for d in result.diagnostics] == ["FLOW_EDGE_LIMIT"]


@pytest.mark.parametrize(
    ("kind", "resource", "expected"),
    [
        ("VARIABLE", None, "USER_INPUT"),
        ("LOCAL", None, "LOCAL_VALUE"),
        ("MODULE", None, "MODULE_OUTPUT"),
        ("OUTPUT", None, "MODULE_OUTPUT"),
        ("RESOURCE", "aws_instance", "RESOURCE_ATTRIBUTE"),
        ("DATA", "aws_ami", "DATA_SOURCE"),
        *[
            ("DATA", r, "SECRET_SOURCE")
            for r in (
                "aws_ssm_parameter",
                "aws_secretsmanager_secret",
                "aws_secretsmanager_secret_version",
                "azurerm_key_vault_secret",
                "google_secret_manager_secret_version",
            )
        ],
    ],
)
def test_source_classification(kind, resource, expected):
    entity = TerraformEntity(
        entity_type=EntityType(kind),
        address="x",
        name="x",
        file_path="main.tf",
        resource_type=resource,
    )
    assert FlowSourceClassifier().classify(entity) == expected
    assert FlowSourceClassifier().classify(None) == "UNKNOWN"


@pytest.mark.parametrize(
    ("resource", "attribute", "expected"),
    [
        ("aws_instance", "user_data", "CODE_EXECUTION"),
        ("aws_launch_template", "user_data", "CODE_EXECUTION"),
        ("aws_iam_policy", "policy", "IAM_POLICY"),
        ("aws_iam_role_policy", "policy", "IAM_POLICY"),
        ("aws_lambda_function", "environment[0].variables", "ENVIRONMENT"),
        ("aws_ecs_task_definition", "container_definitions", "COMMAND"),
        ("aws_ssm_parameter", "value", "SECRET_STORAGE"),
        ("aws_instance", "ami", "UNKNOWN"),
    ],
)
def test_sink_classification(resource, attribute, expected):
    entity = TerraformEntity(
        entity_type=EntityType.RESOURCE,
        address="x",
        name="x",
        file_path="main.tf",
        resource_type=resource,
    )
    assert FlowSinkClassifier().classify(entity, attribute) == expected
    custom = FlowSinkClassifier((SensitiveSinkRule(resource, "custom", "NETWORK"),))
    assert custom.classify(entity, "custom") == "NETWORK"


def test_trace_cycle_depth_path_and_work_limits(tmp_path):
    from unittest.mock import Mock
    from uuid import uuid4

    from app.core.config import Settings
    from app.schemas.flow import FlowEdgeResponse
    from app.services.flow_service import FlowService

    result = analyze_text(
        tmp_path,
        """variable "input" {}
locals {
 a = "${var.input}-${local.b}"
 b = local.a
 c = local.a
}
resource "aws_instance" "web" { user_data = "${local.b}-${local.c}" }
""",
    )
    service = FlowService.__new__(FlowService)
    service.settings = Settings(_env_file=None)
    service.load = Mock(
        return_value=[
            FlowEdgeResponse(
                id=e.id,
                source=e.metadata["source_address"],
                target=e.target_address,
                type=e.edge_type,
                expression=e.expression,
                metadata=e.metadata,
            )
            for e in result.edges
        ]
    )
    traced = service.trace(uuid4(), "var.input", "aws_instance.web.user_data")
    assert traced.found and len(traced.paths) == 2
    assert all(len({n.address for n in path}) == len(path) for path in traced.paths)
    assert not service.trace(uuid4(), "aws_instance.web.user_data", "var.input").found
    service.settings.max_flow_paths = 1
    traced = service.trace(uuid4(), "var.input", "aws_instance.web.user_data")
    assert len(traced.paths) == 1 and traced.truncated
    service.settings.max_flow_search_steps = 1
    traced = service.trace(uuid4(), "var.input", "aws_instance.web.user_data")
    assert not traced.found and traced.truncated and traced.explored_steps == 1


def test_duplicate_local_calls_keep_distinct_addresses(tmp_path):
    (tmp_path / "child").mkdir()
    (tmp_path / "child/main.tf").write_text('variable "x" {}\noutput "x" { value = var.x }')
    result = analyze_text(
        tmp_path,
        """variable "x" {}
module "a" { source = "./child"\n x = var.x }
module "b" { source = "./child"\n x = var.x }
""",
    )
    targets = {t for _, t, _ in pairs(result)}
    assert {"module.a.var.x", "module.b.var.x", "module.a.x", "module.b.x"} <= targets


def test_splat_and_index_normalize_resource_attribute(tmp_path):
    result = analyze_text(
        tmp_path,
        """resource "aws_subnet" "example" {}
locals { ids = aws_subnet.example[*].id }
""",
    )
    assert ("aws_subnet.example.id", "local.ids", "PROPAGATES_THROUGH_LOCAL") in pairs(result)


def test_dynamic_iterator_is_diagnostic_without_invented_source(tmp_path):
    result = analyze_text(
        tmp_path,
        """variable "rules" {}
resource "aws_security_group" "web" {
 dynamic "ingress" {
  for_each = var.rules
  content { cidr_blocks = ingress.value.cidrs }
 }
}
""",
    )
    assert any(d["code"] == "DYNAMIC_ITERATOR_FLOW_UNRESOLVED" for d in result.diagnostics)
    assert not any(s.startswith("ingress") for s, _, _ in pairs(result))


@pytest.mark.parametrize(
    ("collection", "iterator", "keys"),
    [
        ("[{cidr=var.a, ignored=var.b}, {cidr=var.b, ignored=var.a}]", "ingress", ["0", "1"]),
        ("{first={cidr=var.a}, second={cidr=var.b}}", "rule", ["first", "second"]),
    ],
)
def test_literal_dynamic_iterator_projects_fields_without_cross_instance_edges(
    tmp_path, collection, iterator, keys
):
    explicit = f"iterator = {iterator}\n" if iterator != "ingress" else ""
    result = analyze_text(
        tmp_path,
        f"""variable "a" {{}}
variable "b" {{}}
resource "aws_security_group" "web" {{
 dynamic "ingress" {{
  for_each = {collection}
  {explicit}content {{
   cidr_blocks = {iterator}.value.cidr
   description = {iterator}.key
  }}
 }}
}}
""",
    )
    edges = [e for e in result.edges if e.edge_type == "SINKS_TO_RESOURCE_ATTRIBUTE"]
    assert [
        (e.metadata["source_address"], e.metadata["target_address"], e.metadata["iterator_key"])
        for e in edges
    ] == [
        ("var.a", "aws_security_group.web.ingress[0].cidr_blocks", keys[0]),
        ("var.b", "aws_security_group.web.ingress[1].cidr_blocks", keys[1]),
    ]
    assert not any(d["code"] == "DYNAMIC_ITERATOR_FLOW_UNRESOLVED" for d in result.diagnostics)


@pytest.mark.parametrize(
    "dynamic",
    [
        "for_each = var.rules\n content { cidr_blocks = ingress.value.cidr }",
        "for_each = [{cidr=var.a}]\n content { cidr_blocks = upper(ingress.value.cidr) }",
        "for_each = [{cidr=var.a}]\n content { cidr_blocks = ingress.value.missing }",
        'for_each = [{cidr=var.a}]\n content { dynamic "nested" { for_each = [1]\n content { value = nested.value } } }',
    ],
)
def test_unresolved_dynamic_never_claims_complete_or_emits_partial_instance_edges(
    tmp_path, dynamic
):
    result = analyze_text(
        tmp_path,
        f"""variable "a" {{}}
variable "rules" {{}}
resource "aws_security_group" "web" {{
 dynamic "ingress" {{ {dynamic} }}
}}
""",
    )
    assert any(d["code"] == "DYNAMIC_ITERATOR_FLOW_UNRESOLVED" for d in result.diagnostics)
    assert not any(".ingress[" in e.metadata["target_address"] for e in result.edges)


def test_literal_dynamic_stage_becomes_complete_but_unknown_stays_partial(tmp_path):
    from uuid import uuid4

    from app.schemas.analysis import StageStatus
    from app.services.analysis_service import StaticAnalysisService

    file = tmp_path / "main.tf"
    file.write_text("""variable "a" {}
resource "aws_security_group" "web" {
 dynamic "ingress" {
  for_each = [{cidr=var.a}]
  content { cidr_blocks = ingress.value.cidr }
 }
}
""")
    complete = StaticAnalysisService().run(tmp_path, uuid4()).summary
    assert complete.stages["data_flow"].status == StageStatus.COMPLETED
    file.write_text(file.read_text().replace("[{cidr=var.a}]", "var.a"))
    partial = StaticAnalysisService().run(tmp_path, uuid4()).summary
    assert partial.stages["data_flow"].status == StageStatus.PARTIAL


def test_singleton_identity_for_is_precise_but_multiple_items_remain_partial(tmp_path):
    single = analyze_text(
        tmp_path,
        """variable "a" {}
locals { ids = [for item in [var.a] : item] }
""",
    )
    assert ("var.a", "local.ids", "PROPAGATES_THROUGH_LOCAL") in pairs(single)
    assert not any(d["code"] == "COLLECTION_FLOW_AGGREGATED" for d in single.diagnostics)
    assert single.edges[0].metadata["collection_iteration"] is False

    multiple = analyze_text(
        tmp_path,
        """variable "a" {}
variable "b" {}
locals { ids = [for item in [var.a, var.b] : item] }
""",
    )
    assert any(d["code"] == "COLLECTION_FLOW_AGGREGATED" for d in multiple.diagnostics)
    missing = analyze_text(tmp_path, "locals { ids = [for item in [var.missing] : item] }")
    assert any(d["code"] == "COLLECTION_FLOW_AGGREGATED" for d in missing.diagnostics)


def test_dynamic_resource_attribute_is_traced_and_map_order_is_stable(tmp_path):
    result = analyze_text(
        tmp_path,
        """resource "aws_subnet" "first" {}
resource "aws_subnet" "second" {}
resource "aws_security_group" "web" {
 dynamic "ingress" {
  for_each = {z={cidr=aws_subnet.second.cidr_block}, a={cidr=aws_subnet.first.cidr_block}}
  content { cidr_blocks = ingress.value.cidr }
 }
}
""",
    )
    edges = [e for e in result.edges if e.edge_type == "SINKS_TO_RESOURCE_ATTRIBUTE"]
    assert [(e.metadata["source_address"], e.metadata["iterator_key"]) for e in edges] == [
        ("aws_subnet.first.cidr_block", "a"),
        ("aws_subnet.second.cidr_block", "z"),
    ]


def test_dynamic_list_value_and_literal_key_have_separate_instances(tmp_path):
    result = analyze_text(
        tmp_path,
        """variable "a" {}
variable "b" {}
resource "aws_security_group" "web" {
 dynamic "ingress" {
  for_each = [var.a, var.b]
  content {
   cidr_blocks = ingress.value
   description = ingress.key
  }
 }
}
""",
    )
    assert {
        (edge.metadata["source_address"], edge.metadata["target_address"]) for edge in result.edges
    } == {
        ("var.a", "aws_security_group.web.ingress[0].cidr_blocks"),
        ("var.b", "aws_security_group.web.ingress[1].cidr_blocks"),
    }
    assert not result.diagnostics


def test_duplicate_dynamic_labels_remain_partial(tmp_path):
    result = analyze_text(
        tmp_path,
        """variable "a" {}
resource "aws_security_group" "web" {
 dynamic "ingress" {
  for_each = [var.a]
  content { cidr_blocks = ingress.value }
 }
 dynamic "ingress" {
  for_each = [var.a]
  content { cidr_blocks = ingress.value }
 }
}
""",
    )
    assert any(d["code"] == "DYNAMIC_ITERATOR_FLOW_UNRESOLVED" for d in result.diagnostics)
    assert not any(".ingress[" in e.metadata["target_address"] for e in result.edges)


def test_resource_for_each_iterator_is_reported_as_unresolved(tmp_path):
    result = analyze_text(
        tmp_path,
        """variable "rules" {}
resource "aws_instance" "web" {
 for_each = var.rules
 user_data = each.value.script
}
""",
    )
    assert any(d["code"] == "RESOURCE_ITERATOR_FLOW_UNRESOLVED" for d in result.diagnostics)


def test_dynamic_output_consumed_by_another_resource_stays_partial(tmp_path):
    result = analyze_text(
        tmp_path,
        """variable "a" {}
resource "aws_security_group" "web" {
 dynamic "ingress" {
  for_each = [var.a]
  content { cidr_blocks = ingress.value }
 }
}
resource "aws_instance" "other" {
 user_data = aws_security_group.web.ingress[0].cidr_blocks
}
""",
    )
    assert any(d["code"] == "DYNAMIC_ITERATOR_FLOW_UNRESOLVED" for d in result.diagnostics)
    assert not any(".ingress[" in e.metadata["target_address"] for e in result.edges)


def test_dynamic_inside_static_block_stays_partial(tmp_path):
    result = analyze_text(
        tmp_path,
        """variable "a" {}
resource "aws_security_group" "web" {
 outer {
  dynamic "ingress" {
   for_each = [var.a]
   content { cidr_blocks = ingress.value }
  }
 }
}
""",
    )
    assert any(d["code"] == "DYNAMIC_ITERATOR_FLOW_UNRESOLVED" for d in result.diagnostics)
    assert not any(".ingress[" in e.metadata["target_address"] for e in result.edges)


@pytest.mark.parametrize(
    "body",
    [
        # RDS: nullable input collection and a field projection.
        """dynamic "parameter" {
 for_each = var.parameters != null ? var.parameters : []
 content { name = parameter.value.name }
}""",
        # Security group: conditional singleton list of an unknown object.
        """dynamic "timeouts" {
 for_each = var.timeouts != null ? [var.timeouts] : []
 content { create = timeouts.value.create }
}""",
        # EKS: dynamic blocks nested within another dynamic block.
        """dynamic "network" {
 for_each = var.network != null ? [var.network] : []
 content {
  dynamic "config" {
   for_each = var.config != null ? [var.config] : []
   content { enabled = config.value.enabled }
  }
 }
}""",
        # VPC: opaque collection and a function applied to the iterator.
        """dynamic "ingress" {
 for_each = var.ingress
 content { cidr_blocks = lookup(ingress.value, "cidr_blocks", "") }
}""",
    ],
)
def test_observed_aws_module_iterator_patterns_remain_partial(tmp_path, body):
    result = analyze_text(
        tmp_path,
        f"""variable "parameters" {{}}
variable "timeouts" {{}}
variable "network" {{}}
variable "config" {{}}
variable "ingress" {{}}
resource "aws_security_group" "example" {{
 {body}
}}
""",
    )
    assert any(d["code"] == "DYNAMIC_ITERATOR_FLOW_UNRESOLVED" for d in result.diagnostics)
    assert not any(e.metadata.get("object_precision") == "instance" for e in result.edges)


@pytest.mark.parametrize(
    ("collection", "value", "expected_field", "conditional"),
    [
        ("var.rules", "ingress.value.cidr", "cidr", False),
        ("var.rules != null ? var.rules : []", "ingress.value.cidr", "cidr", True),
        ("var.rules != null ? [var.rules] : []", "ingress.value.cidr", "cidr", True),
        ("var.rules == null ? [] : var.rules", "ingress.value.cidr", "cidr", True),
        ("var.rules", 'lookup(ingress.value, "cidr", null)', "cidr", True),
        ("local.rules", "ingress.value.cidr", "cidr", False),
    ],
)
def test_unknown_dynamic_records_only_aggregate_projection(
    tmp_path, collection, value, expected_field, conditional
):
    result = analyze_text(
        tmp_path,
        f"""variable "rules" {{}}
locals {{ rules = var.rules }}
resource "aws_security_group" "web" {{
 dynamic "ingress" {{
  for_each = {collection}
  content {{ cidr_blocks = {value} }}
 }}
}}
""",
    )
    aggregate = [
        e
        for e in result.edges
        if e.metadata.get("object_precision") == "aggregate"
        and e.metadata.get("iterator_projection")
    ]
    assert len(aggregate) == 1
    edge = aggregate[0]
    assert edge.metadata["source_address"] == (
        "local.rules" if collection == "local.rules" else "var.rules"
    )
    assert edge.metadata["target_address"] == "aws_security_group.web.ingress.cidr_blocks"
    assert edge.metadata["iterator_projection"] == expected_field
    assert edge.metadata["conditional"] is conditional
    assert edge.metadata["collection_iteration"] is True
    assert "[0]" not in edge.metadata["target_address"]
    assert any(d["code"] == "DYNAMIC_ITERATOR_FLOW_UNRESOLVED" for d in result.diagnostics)
    from app.correlation.domain import PathQuality
    from app.correlation.scoring import path_quality
    from app.schemas.flow import FlowEdgeResponse

    observed = FlowEdgeResponse(
        id=edge.id,
        source=edge.metadata["source_address"],
        target=edge.metadata["target_address"],
        type=edge.edge_type,
        expression=edge.expression,
        metadata=edge.metadata,
    )
    assert path_quality([observed]) == PathQuality.PARTIAL


@pytest.mark.parametrize(
    ("collection", "value"),
    [
        ("var.a != null ? var.a : var.b", "ingress.value.cidr"),
        ("var.a", "other.value.cidr"),
        ("var.a", 'lookup(ingress.value, "cidr", var.b)'),
        ("var.a", "upper(ingress.value.cidr)"),
        ("var.missing", "ingress.value.cidr"),
    ],
)
def test_unknown_or_ambiguous_iterator_never_narrows_the_source(tmp_path, collection, value):
    result = analyze_text(
        tmp_path,
        f"""variable "a" {{}}
variable "b" {{}}
resource "aws_security_group" "web" {{
 dynamic "ingress" {{
  for_each = {collection}
  content {{ cidr_blocks = {value} }}
 }}
}}
""",
    )
    assert not any(e.metadata.get("iterator_projection") for e in result.edges)
    assert any(d["code"] == "DYNAMIC_ITERATOR_FLOW_UNRESOLVED" for d in result.diagnostics)


def test_local_collection_keeps_all_conditional_candidate_sources(tmp_path):
    result = analyze_text(
        tmp_path,
        """variable "choose" {}
variable "first" {}
variable "second" {}
locals { rules = var.choose ? var.first : var.second }
resource "aws_security_group" "web" {
 dynamic "ingress" {
  for_each = local.rules
  content { cidr_blocks = ingress.value.cidr }
 }
}
""",
    )
    observed = pairs(result)
    assert ("var.first", "local.rules", "PROPAGATES_THROUGH_LOCAL") in observed
    assert ("var.second", "local.rules", "PROPAGATES_THROUGH_LOCAL") in observed
    assert (
        "local.rules",
        "aws_security_group.web.ingress.cidr_blocks",
        "SINKS_TO_RESOURCE_ATTRIBUTE",
    ) in observed
    assert any(d["code"] == "DYNAMIC_ITERATOR_FLOW_UNRESOLVED" for d in result.diagnostics)


def test_nested_shadowed_iterator_is_not_attributed_to_outer_collection(tmp_path):
    result = analyze_text(
        tmp_path,
        """variable "outer" {}
variable "inner" {}
resource "aws_security_group" "web" {
 dynamic "outer" {
  iterator = item
  for_each = var.outer
  content {
   description = item.value.description
   dynamic "inner" {
    iterator = item
    for_each = var.inner
    content { cidr_blocks = item.value.cidr }
   }
  }
 }
}
""",
    )
    projections = [e for e in result.edges if e.metadata.get("iterator_projection")]
    assert [(e.metadata["source_address"], e.metadata["target_address"]) for e in projections] == [
        ("var.outer", "aws_security_group.web.outer.description")
    ]
    assert any(d["code"] == "DYNAMIC_ITERATOR_FLOW_UNRESOLVED" for d in result.diagnostics)


def test_nested_attribute_indexes_align_with_reference(tmp_path):
    result = analyze_text(
        tmp_path,
        """variable "encrypted" {}
resource "aws_instance" "web" {
 root_block_device { encrypted = var.encrypted }
}
output "encrypted" { value = aws_instance.web.root_block_device[0].encrypted }
""",
    )
    assert (
        "var.encrypted",
        "aws_instance.web.root_block_device.encrypted",
        "SINKS_TO_RESOURCE_ATTRIBUTE",
    ) in pairs(result)
    assert (
        "aws_instance.web.root_block_device.encrypted",
        "output.encrypted",
        "PASSES_TO_OUTPUT",
    ) in pairs(result)
    assert result.edges[0].attribute_name == "root_block_device[0].encrypted"


SENSITIVE_SINKS = {
    "aws_launch_configuration.boot.user_data": "CODE_EXECUTION",
    "aws_instance.encoded.user_data_base64": "CODE_EXECUTION",
    "google_compute_instance.vm.metadata_startup_script": "CODE_EXECUTION",
    "azurerm_linux_virtual_machine.vm.custom_data": "CODE_EXECUTION",
    "aws_security_group.web.ingress.cidr_blocks": "NETWORK",
    "aws_security_group.web.egress.cidr_blocks": "NETWORK",
    "aws_security_group_rule.ssh.cidr_blocks": "NETWORK",
    "aws_vpc_security_group_ingress_rule.https.cidr_ipv4": "NETWORK",
    "aws_db_instance.db.publicly_accessible": "NETWORK",
    "aws_instance.encoded.associate_public_ip_address": "NETWORK",
    "google_compute_firewall.web.source_ranges": "NETWORK",
    "azurerm_network_security_rule.web.source_address_prefix": "NETWORK",
    "aws_db_instance.db.password": "CREDENTIAL",
    "aws_rds_cluster.db.master_password": "CREDENTIAL",
    "aws_docdb_cluster.db.master_password": "CREDENTIAL",
    "aws_redshift_cluster.db.master_password": "CREDENTIAL",
    "aws_elasticache_replication_group.cache.auth_token": "CREDENTIAL",
    "azurerm_linux_virtual_machine.vm.admin_password": "CREDENTIAL",
    "google_sql_user.app.password": "CREDENTIAL",
    "aws_iam_role.app.assume_role_policy": "IAM_POLICY",
    "aws_iam_user_policy.app.policy": "IAM_POLICY",
    "aws_iam_group_policy.app.policy": "IAM_POLICY",
    "aws_s3_bucket_policy.app.policy": "IAM_POLICY",
    "aws_kms_key.app.policy": "IAM_POLICY",
    "aws_secretsmanager_secret_version.app.secret_string": "SECRET_STORAGE",
}


def test_sensitive_sink_categories_fixture():
    result = analyze("sensitive_sinks")
    categories = {e.target_address: e.metadata["sink_category"] for e in result.edges}
    for address, expected in SENSITIVE_SINKS.items():
        assert categories.get(address) == expected, address
    # Edge-level and endpoint-level categories agree.
    assert all(
        e.metadata["sink_category"] == e.metadata["target"]["sink_category"] for e in result.edges
    )
    # Non-sink attributes stay UNKNOWN, including references between the listed resources.
    assert categories["aws_s3_bucket.logs.bucket"] == "UNKNOWN"
    assert categories["aws_security_group_rule.ssh.security_group_id"] == "UNKNOWN"
    assert not result.diagnostics


def test_sensitive_input_marks_endpoint_and_keeps_user_input():
    result = analyze("sensitive_sinks")
    sources = {e.metadata["source_address"]: e.metadata["source"] for e in result.edges}
    secret = sources["var.db_password"]
    assert secret["source_category"] == "USER_INPUT"
    assert secret["sensitive_input"] is True
    for address in ("var.script", "var.cidr", "var.public", "var.policy"):
        assert sources[address]["sensitive_input"] is False
    # Non-variable endpoints never carry the flag.
    assert sources["aws_security_group.web.id"]["sensitive_input"] is False
    assert all(e.metadata["target"]["sensitive_input"] is False for e in result.edges)


def test_sensitive_input_on_child_module_variable(tmp_path):
    (tmp_path / "modules" / "db").mkdir(parents=True)
    (tmp_path / "main.tf").write_text(
        'variable "pw" {}\nmodule "db" {\n  source = "./modules/db"\n  password = var.pw\n}\n'
    )
    (tmp_path / "modules" / "db" / "main.tf").write_text(
        'variable "password" {\n  sensitive = true\n}\n'
        'resource "aws_db_instance" "db" {\n  password = var.password\n}\n'
    )
    result = DataFlowAnalyzer().analyze(tmp_path)
    edges = {(e.metadata["source_address"], e.target_address): e for e in result.edges}
    passed = edges[("var.pw", "module.db.var.password")]
    assert passed.metadata["source"]["sensitive_input"] is False
    assert passed.metadata["target"]["sensitive_input"] is True
    sink = edges[("module.db.var.password", "module.db.aws_db_instance.db.password")]
    assert sink.metadata["source"]["sensitive_input"] is True
    assert sink.metadata["sink_category"] == "CREDENTIAL"


def test_default_sink_rules_are_unique():
    keys = [(r.resource_type, r.attribute) for r in DEFAULT_SINK_RULES]
    assert len(keys) == len(set(keys))
    assert {r.category for r in DEFAULT_SINK_RULES} >= {
        "CODE_EXECUTION",
        "NETWORK",
        "CREDENTIAL",
        "IAM_POLICY",
        "SECRET_STORAGE",
    }
