from uuid import uuid4

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.ai.storage import RunStore, input_key, metadata


def args():
    return dict(
        owner_id=uuid4(),
        scan_id=uuid4(),
        module_id=uuid4(),
        version_id=uuid4(),
        source_digest="a" * 64,
        graph={"nodes": []},
        findings=[],
        provider="openai",
        model="model",
        prompt_version="1",
        harness_version="1",
        validation_version="1",
        options={},
    )


def test_reuse_key_covers_scope_and_conditions():
    values = args()
    original = input_key(**values)
    for name, value in [
        ("model", "other"),
        ("source_digest", "b" * 64),
        ("owner_id", uuid4()),
        ("graph", {"nodes": ["x"]}),
        ("findings", [{"id": "x"}]),
        ("validation_version", "2"),
        ("options", {"depth": 2}),
    ]:
        assert original != input_key(**(values | {name: value}))


def test_history_and_reuse_are_owner_scoped():
    engine = create_engine("sqlite://")
    metadata.create_all(engine)  # Isolated test database only.
    values = args()
    key = input_key(**values)
    with Session(engine) as session:
        store = RunStore(session)
        run = store.create(
            **{
                name: values[name]
                for name in (
                    "owner_id",
                    "scan_id",
                    "module_id",
                    "version_id",
                    "source_digest",
                    "provider",
                    "model",
                    "prompt_version",
                    "harness_version",
                    "validation_version",
                )
            },
            key=key,
        )
        assert store.reusable(values["owner_id"], values["scan_id"], key) is None
        assert not store.complete(uuid4(), run, {"total_tokens": 2}, 20)
        assert store.complete(values["owner_id"], run, {"total_tokens": 2, "risks": []}, 20)
        assert not store.complete(values["owner_id"], run, {"total_tokens": 2}, 20)
        assert store.reusable(values["owner_id"], values["scan_id"], key)["id"] == str(run)
        assert store.get(uuid4(), values["scan_id"], run) is None
        assert store.history(uuid4(), values["scan_id"]) == []
        session.commit()
    with Session(engine) as session:
        assert (
            RunStore(session).get(values["owner_id"], values["scan_id"], run)["status"]
            == "COMPLETED"
        )
