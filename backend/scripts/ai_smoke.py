"""Explicit paid smoke test using synthetic data; never run from pytest."""

import argparse
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from app.ai.harness import AnalysisContext, run_analysis
from app.ai.provider import OpenAIConfig, OpenAIProvider, ProviderError
from app.schemas.graph import GraphNodeResponse, GraphResponse
from app.storage.snapshots import SnapshotStore


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--confirm-paid", action="store_true")
    parser.add_argument(
        "--ping", action="store_true", help="하네스 없이 짧은 요청 1회로 응답 수신만 확인"
    )
    # Reasoning models (e.g. gpt-oss) spend output tokens on reasoning; raise these if the
    # harness stops with an incomplete response. Defaults keep the original smoke limits.
    parser.add_argument("--max-output-tokens", type=int, default=500)
    parser.add_argument("--max-total-tokens", type=int, default=3000)
    args = parser.parse_args()
    if not args.confirm_paid:
        parser.error("실제 API 비용 발생을 허용하려면 --confirm-paid가 필요합니다")
    try:
        config = OpenAIConfig.from_env()
        print(f"provider={config.flavor} model={config.model} base_url={config.base_url}")
        if args.ping:
            ping(config)
            return
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            source.mkdir()
            (source / "main.tf").write_text('resource "aws_security_group" "example" {}\n')
            store = SnapshotStore(root / "snapshots", 100000)
            snapshot = store.save(source)
            scan_id, finding_id = uuid4(), uuid4()
            graph = GraphResponse(
                nodes=[
                    GraphNodeResponse(
                        id="node-a",
                        address="aws_security_group.example",
                        type="RESOURCE",
                        metadata={},
                        file_path="main.tf",
                        line_start=1,
                        line_end=1,
                    )
                ],
                edges=[],
            )
            finding = SimpleNamespace(
                id=finding_id,
                scan_id=scan_id,
                scanner="checkov",
                rule_id="CKV_SYNTHETIC",
                resource="aws_security_group.example",
            )
            context = AnalysisContext(
                scan_id,
                uuid4(),
                uuid4(),
                snapshot.sha256,
                snapshot.manifest,
                snapshot.manifest_sha256,
                graph,
                [finding],
                store,
            )
            report = run_analysis(
                context,
                OpenAIProvider(config),
                max_calls=2,
                timeout=45,
                max_output_tokens=args.max_output_tokens,
                max_total_tokens=args.max_total_tokens,
            )
            print(
                json.dumps(
                    {
                        "tool_calls": report["tool_calls"],
                        "total_tokens": report["total_tokens"],
                        "verified_risks": len(report["risks"]),
                        "rejected": report["rejected_count"],
                    },
                    ensure_ascii=False,
                )
            )
            if not report["risks"]:
                raise ProviderError(
                    "모델이 검증 가능한 위험을 반환하지 않아 전체 근거 검증을 확인하지 못했습니다."
                )
    except (ProviderError, ValueError) as exc:
        status = getattr(exc, "status_code", None)
        print(f"Smoke test failed: {exc}" + (f" (HTTP {status})" if status else ""))
        raise SystemExit(1) from None


def ping(config):
    response = OpenAIProvider(config, transport=None).respond(
        {
            "instructions": "Reply with the single word: pong",
            "input": [{"role": "user", "content": "ping"}],
            "max_output_tokens": 500,
        },
        45,
    )
    text = "".join(
        part.get("text", "")
        for item in response.get("output", [])
        if isinstance(item, dict) and item.get("type") == "message"
        for part in item.get("content", [])
        if isinstance(part, dict) and part.get("type") == "output_text"
    )
    print(
        json.dumps(
            {
                "status": response.get("status"),
                "model": response.get("model"),
                "output_text": text[:200],
                "usage": response.get("usage"),
            },
            ensure_ascii=False,
        )
    )
    if response.get("status") != "completed":
        raise ProviderError("응답이 완료 상태가 아닙니다.")


if __name__ == "__main__":
    main()
