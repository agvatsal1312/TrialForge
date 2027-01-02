"""Unit and edge-case tests for the immutable 7-phase build DAG."""

from __future__ import annotations

import pytest

from app.core.build import (
    DEFAULT_BUILD_DAG,
    BuildDAG,
    DAGValidationError,
    StepContext,
    StepId,
    StepOutcome,
    StepSpec,
    build_default_dag,
)


def test_default_dag_waves_order_and_all_eight_artifacts() -> None:
    dag = DEFAULT_BUILD_DAG
    assert dag.step_ids == (
        StepId.INGEST_NORMALIZE,
        StepId.MATCH_LIBRARY,
        StepId.ECRF_COLLATION,
        StepId.CDASH_ALIGNMENT,
        StepId.DTA,
        StepId.DMP,
        StepId.EDIT_CHECKS,
        StepId.REPORT_LIST,
        StepId.SDTM_METADATA,
        StepId.VERIFY_LINEAGE,
    )
    assert dag.execution_waves == (
        (StepId.INGEST_NORMALIZE,),
        (StepId.MATCH_LIBRARY,),
        (StepId.ECRF_COLLATION,),
        (StepId.CDASH_ALIGNMENT, StepId.DTA, StepId.DMP),
        (StepId.EDIT_CHECKS, StepId.REPORT_LIST),
        (StepId.SDTM_METADATA,),
        (StepId.VERIFY_LINEAGE,),
    )
    # Exact full adjacency from docs/DESIGN_DOC.md section 4.3 (all 10 nodes, 15 edges).
    assert {sid: dag.dependencies_of(sid) for sid in dag.step_ids} == {
        StepId.INGEST_NORMALIZE: (),
        StepId.MATCH_LIBRARY: (StepId.INGEST_NORMALIZE,),
        StepId.ECRF_COLLATION: (StepId.MATCH_LIBRARY,),
        StepId.CDASH_ALIGNMENT: (StepId.ECRF_COLLATION,),
        StepId.DTA: (StepId.INGEST_NORMALIZE, StepId.ECRF_COLLATION),
        StepId.DMP: (StepId.ECRF_COLLATION,),
        StepId.EDIT_CHECKS: (StepId.ECRF_COLLATION, StepId.DMP),
        StepId.REPORT_LIST: (StepId.DTA, StepId.DMP),
        StepId.SDTM_METADATA: (
            StepId.CDASH_ALIGNMENT,
            StepId.DTA,
            StepId.EDIT_CHECKS,
            StepId.REPORT_LIST,
        ),
        StepId.VERIFY_LINEAGE: (StepId.SDTM_METADATA,),
    }
    assert set(dag.artifact_to_step.keys()) == {
        "ecrf",
        "collation",
        "cdash",
        "dta",
        "dmp",
        "edit_checks",
        "report_list",
        "sdtm",
    }
    assert dag.step_for_artifact("collation") == StepId.ECRF_COLLATION
    assert dag.step_for_artifact("dta") == StepId.DTA
    assert build_default_dag().step_ids == dag.step_ids


def test_topological_order_independent_of_declaration_order() -> None:
    rebuilt = BuildDAG(spec for spec in reversed(DEFAULT_BUILD_DAG.steps))
    assert rebuilt.step_ids == DEFAULT_BUILD_DAG.step_ids
    assert rebuilt.execution_waves == DEFAULT_BUILD_DAG.execution_waves


def test_closures_subgraph_and_induced_waves() -> None:
    dag = DEFAULT_BUILD_DAG
    assert dag.downstream_closure([StepId.DTA]) == (
        StepId.DTA,
        StepId.REPORT_LIST,
        StepId.SDTM_METADATA,
        StepId.VERIFY_LINEAGE,
    )
    assert dag.downstream_closure([StepId.REPORT_LIST, StepId.DTA, StepId.DTA]) == (
        StepId.DTA,
        StepId.REPORT_LIST,
        StepId.SDTM_METADATA,
        StepId.VERIFY_LINEAGE,
    )
    assert dag.upstream_closure([StepId.REPORT_LIST]) == (
        StepId.INGEST_NORMALIZE,
        StepId.MATCH_LIBRARY,
        StepId.ECRF_COLLATION,
        StepId.DTA,
        StepId.DMP,
        StepId.REPORT_LIST,
    )
    sub = dag.subgraph_for([StepId.DTA, StepId.DMP])
    assert sub.execution_waves == (
        (StepId.DTA, StepId.DMP),
        (StepId.EDIT_CHECKS, StepId.REPORT_LIST),
        (StepId.SDTM_METADATA,),
        (StepId.VERIFY_LINEAGE,),
    )
    assert sub.dependencies_of(StepId.DTA) == ()
    assert sub.dependencies_of(StepId.EDIT_CHECKS) == (StepId.DMP,)
    assert dag.execution_waves_for([StepId.CDASH_ALIGNMENT, StepId.DMP]) == (
        (StepId.CDASH_ALIGNMENT, StepId.DMP),
    )
    assert dag.downstream_closure([]) == ()
    assert dag.execution_waves_for([]) == ()


def test_validation_rejects_bad_specs_and_invalid_graphs() -> None:
    with pytest.raises(DAGValidationError, match="step_id"):
        StepSpec(step_id="  ", label="Blank", phase="1")
    with pytest.raises(DAGValidationError, match="label"):
        StepSpec(step_id="a", label="", phase="1")
    with pytest.raises(DAGValidationError, match="phase"):
        StepSpec(step_id="a", label="A", phase=" ")
    with pytest.raises(DAGValidationError, match="sequence of strings"):
        StepSpec(step_id="a", label="A", phase="1", artifacts="ecrf")  # type: ignore[arg-type]

    deps = ["a"]
    spec_b = StepSpec("b", "B", "2", depends_on=deps)  # type: ignore[arg-type]
    deps.append("evil")
    assert spec_b.depends_on == ("a",)
    assert BuildDAG(()).step_ids == ()

    with pytest.raises(DAGValidationError, match="Duplicate step_id"):
        BuildDAG([StepSpec("a", "A", "1"), StepSpec("a", "A2", "2")])
    with pytest.raises(DAGValidationError, match="Blank artifact"):
        BuildDAG([StepSpec("a", "A", "1", artifacts=(" ",))])
    with pytest.raises(DAGValidationError, match="claimed by both"):
        BuildDAG([StepSpec("a", "A", "1", artifacts=("dta",)), StepSpec("b", "B", "2", artifacts=("dta",))])
    with pytest.raises(DAGValidationError, match="Self-dependency"):
        BuildDAG([StepSpec("a", "A", "1", depends_on=("a",))])
    with pytest.raises(DAGValidationError, match="Duplicate dependency"):
        BuildDAG([StepSpec("a", "A", "1"), StepSpec("b", "B", "2", depends_on=("a", "a"))])
    with pytest.raises(DAGValidationError, match="unknown step"):
        BuildDAG([StepSpec("a", "A", "1", depends_on=("ghost",))])
    with pytest.raises(DAGValidationError, match=r"a -> b -> a"):
        BuildDAG(
            [
                StepSpec("r", "Root", "0"),
                StepSpec("a", "A", "1", depends_on=("r", "b")),
                StepSpec("b", "B", "2", depends_on=("a",)),
            ]
        )


def test_unknown_lookups_immutability_and_handler_validation() -> None:
    dag = DEFAULT_BUILD_DAG
    with pytest.raises(KeyError, match="Unknown build step"):
        dag.get_step("nope")
    with pytest.raises(KeyError, match="Unknown build step"):
        dag.downstream_closure(["nope"])
    with pytest.raises(KeyError, match="No build step produces artifact"):
        dag.step_for_artifact("unknown_artifact")

    with pytest.raises(TypeError):
        dag.artifact_to_step["extra"] = "bad"  # type: ignore[index]
    ctx = StepContext(study_id="CARD-501", version_id="1.0", build_run_id="r1", outputs={"a": 1})
    assert ctx.is_cancelled() is False
    with pytest.raises(TypeError):
        ctx.outputs["b"] = 2  # type: ignore[index]

    def _noop(context: StepContext) -> StepOutcome:
        return StepOutcome(step_id=StepId.INGEST_NORMALIZE, summary={"study": context.study_id})

    handlers = {sid: _noop for sid in dag.step_ids}
    dag.validate_handlers(handlers)
    missing = {k: v for k, v in handlers.items() if k != StepId.DTA}
    with pytest.raises(DAGValidationError, match="missing handlers"):
        dag.validate_handlers(missing)
    with pytest.raises(DAGValidationError, match="unknown handlers"):
        dag.validate_handlers({**handlers, "rogue": _noop})
