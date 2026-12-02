"""Server-side Sankey chains: the same real two-step joins the frontend used to compute (#67 item 5)."""

from uuid import uuid4

from app.schemas.flow import FlowEdgeResponse, FlowNode
from app.services.flow_chains import ENDS_HERE, OPAQUE, flow_links, group_of


def node(address, entity_address, **extra):
    return FlowNode(id=address, address=address, entity_address=entity_address, **extra)


def edge(source, target, **metadata):
    return FlowEdgeResponse(
        id=uuid4(), source=source, target=target, type="FLOWS_TO", metadata=metadata
    )


def bands(links, col):
    return [(link.source, link.target, link.value, link.kind) for link in links if link.col == col]


def table(nodes):
    return {n.address: n for n in nodes}


def test_groups_follow_the_address_prefix():
    assert group_of("var.name") == "var.*" and group_of("output.x") == "output.*"
    assert group_of("module.net.aws_x.y") == "module.*" and group_of("local.a") == "local.*"
    assert group_of("data.aws_azs.all") == "data.*"
    assert group_of("aws_s3_bucket.logs.bucket") == "aws_s3_bucket.*"
    assert group_of("") == ""


def test_joins_on_entity_address_var_to_resource_to_output():
    nodes = table(
        [
            node("var.name", "var.name"),
            node("aws_s3_bucket.logs.bucket", "aws_s3_bucket.logs"),
            node("aws_s3_bucket.logs.id", "aws_s3_bucket.logs"),
            node("output.bucket_id", "output.bucket_id"),
        ]
    )
    edges = [
        edge("var.name", "aws_s3_bucket.logs.bucket"),
        edge("aws_s3_bucket.logs.id", "output.bucket_id"),
    ]
    links = flow_links(edges, nodes)
    # The first flow reaches the bucket, and the bucket's next flow reaches the output: a real chain.
    assert ("var.*", "aws_s3_bucket.*", 1, "normal") in bands(links, 0)
    assert ("aws_s3_bucket.*", "output.*", 1, "normal") in bands(links, 1)
    # The second flow reaches an output that continues nowhere.
    assert ("output.*", ENDS_HERE, 1, "normal") in bands(links, 1)


def test_a_flow_with_no_continuation_ends_there_and_no_sink_is_invented():
    nodes = table([node("var.a", "var.a"), node("aws_x.y.z", "aws_x.y")])
    links = flow_links([edge("var.a", "aws_x.y.z")], nodes)
    assert [link.target for link in links if link.col == 1] == [ENDS_HERE]
    assert all(link.target not in {"UNKNOWN", "unknown"} for link in links)


def test_opaque_unresolved_and_external_flows_keep_their_own_group():
    nodes = table(
        [
            node("var.a", "var.a"),
            node("module.n.out", "module.n", opaque=True),
            node("ext.x.y", "ext.x", external=True),
        ]
    )
    edges = [
        edge("var.a", "module.n.out"),
        edge("var.a", "x.y", resolved=False),
        edge("var.a", "ext.x.y"),
    ]
    last = [link for link in flow_links(edges, nodes) if link.col == 1]
    # Three different entities were reached, so three bands, all ending in the one opaque group.
    assert sorted((link.source, link.target, link.value, link.kind) for link in last) == [
        ("ext.*", OPAQUE, 1, "opaque"),
        ("module.*", OPAQUE, 1, "opaque"),
        ("x.*", OPAQUE, 1, "opaque"),
    ]


def test_data_source_inflow_is_marked_and_duplicates_add_up():
    nodes = table(
        [
            node("data.aws_azs.all", "data.aws_azs.all", source_category="DATA_SOURCE"),
            node("aws_subnet.a.az", "aws_subnet.a"),
        ]
    )
    links = flow_links(
        [edge("data.aws_azs.all", "aws_subnet.a.az"), edge("data.aws_azs.all", "aws_subnet.a.az")],
        nodes,
    )
    assert bands(links, 0) == [("data.*", "aws_subnet.*", 2, "source")]


def test_cycles_terminate_and_count_each_edge_once_per_continuation():
    nodes = table([node("a.x.p", "a.x"), node("b.y.q", "b.y")])
    # a.x -> b.y -> a.x: each flow continues into the other; there is no recursion to loop on.
    links = flow_links([edge("a.x.p", "b.y.q"), edge("b.y.q", "a.x.p")], nodes)
    assert sum(link.value for link in links if link.col == 0) == 2
    assert sum(link.value for link in links if link.col == 1) == 2
    assert flow_links([], {}) == []


def test_missing_node_info_falls_back_to_the_first_two_address_segments():
    links = flow_links([edge("var.a", "aws_s3_bucket.logs.bucket")], {})
    assert bands(links, 0) == [("var.*", "aws_s3_bucket.*", 1, "normal")]
