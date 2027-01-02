"""Immutable, validated 7-phase study build DAG and step execution contract.

Matches the forward-only architecture in ``docs/DESIGN_DOC.md`` section 4.3:
``ingest_normalize -> match_library -> ecrf_collation -> (cdash, dta, dmp) ->
(edit_checks, report_list) -> sdtm_metadata -> verify_lineage`` with exact side edges
``ingest_normalize -> dta`` and ``ecrf_collation -> edit_checks``.

Pure graph logic with zero database or HTTP coupling so both full builds and targeted
amendment / hypothetical reruns can plan deterministic, parallelizable execution waves.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import Any


class StepId(StrEnum):
    """Canonical node identifiers for the 7-phase TrialForge build DAG."""

    INGEST_NORMALIZE = "ingest_normalize"
    MATCH_LIBRARY = "match_library"
    ECRF_COLLATION = "ecrf_collation"
    CDASH_ALIGNMENT = "cdash_alignment"
    DTA = "dta"
    DMP = "dmp"
    EDIT_CHECKS = "edit_checks"
    REPORT_LIST = "report_list"
    SDTM_METADATA = "sdtm_metadata"
    VERIFY_LINEAGE = "verify_lineage"


class DAGValidationError(ValueError):
    """Raised when a build DAG violates uniqueness, reference, or acyclicity invariants."""


def _never_cancelled() -> bool:
    return False


def _as_str_tuple(value: Sequence[str], field_name: str, step_id: str) -> tuple[str, ...]:
    if isinstance(value, (str, bytes)):
        raise DAGValidationError(f"{field_name} must be a sequence of strings on step {step_id!r}")
    return tuple(value)


@dataclass(frozen=True)
class StepSpec:
    """Static definition of a single DAG step."""

    step_id: str
    label: str
    phase: str
    depends_on: tuple[str, ...] = ()
    artifacts: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.step_id or not self.step_id.strip():
            raise DAGValidationError("step_id cannot be blank")
        if not self.label or not self.label.strip():
            raise DAGValidationError(f"label cannot be blank for step {self.step_id!r}")
        if not self.phase or not self.phase.strip():
            raise DAGValidationError(f"phase cannot be blank for step {self.step_id!r}")
        object.__setattr__(self, "depends_on", _as_str_tuple(self.depends_on, "depends_on", self.step_id))
        object.__setattr__(self, "artifacts", _as_str_tuple(self.artifacts, "artifacts", self.step_id))


@dataclass(frozen=True)
class StepContext:
    """Read-only runtime envelope passed to each step handler during execution."""

    study_id: str
    version_id: str
    build_run_id: str
    is_cancelled: Callable[[], bool] = _never_cancelled
    outputs: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "outputs", MappingProxyType(dict(self.outputs)))


@dataclass(frozen=True)
class StepOutcome:
    """Structured result emitted by a completed step handler."""

    step_id: str
    output: Any = None
    summary: dict[str, Any] = field(default_factory=dict)
    artifacts_written: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()


StepHandler = Callable[[StepContext], StepOutcome]


def _find_cycle(adjacency: Mapping[str, tuple[str, ...]], order_hint: Sequence[str]) -> list[str]:
    """Return a deterministic cycle path ``[a, b, ..., a]`` using three-color DFS."""
    unvisited, visiting, visited = 0, 1, 2
    state: dict[str, int] = dict.fromkeys(order_hint, unvisited)
    stack: list[str] = []

    def _dfs(node: str) -> list[str] | None:
        state[node] = visiting
        stack.append(node)
        for nxt in adjacency[node]:
            nxt_state = state[nxt]
            if nxt_state == visiting:
                return [*stack[stack.index(nxt) :], nxt]
            if nxt_state == unvisited:
                found = _dfs(nxt)
                if found is not None:
                    return found
        stack.pop()
        state[node] = visited
        return None

    for root in order_hint:
        if state[root] == unvisited:
            cycle = _dfs(root)
            if cycle is not None:
                return cycle
    return []  # pragma: no cover - reachable only if caller invokes on an acyclic graph


class BuildDAG:
    """Validated, immutable directed acyclic graph of study build steps.

    Precomputes canonical topological order and parallelizable execution waves on init
    so invalid graphs cannot be constructed and steady-state lookups are O(1).
    """

    def __init__(self, steps: Sequence[StepSpec]) -> None:
        step_list = tuple(steps)
        by_id: dict[str, StepSpec] = {}
        artifact_owner: dict[str, str] = {}

        for spec in step_list:
            sid = spec.step_id
            if sid in by_id:
                raise DAGValidationError(f"Duplicate step_id {sid!r}")
            by_id[sid] = spec
            for art in spec.artifacts:
                if not art or not art.strip():
                    raise DAGValidationError(f"Blank artifact name declared on step {sid!r}")
                prev_owner = artifact_owner.get(art)
                if prev_owner is not None:
                    raise DAGValidationError(
                        f"Artifact {art!r} is claimed by both {prev_owner!r} and {sid!r}"
                    )
                artifact_owner[art] = sid

        deps_map: dict[str, tuple[str, ...]] = {}
        dependents_lists: dict[str, list[str]] = {sid: [] for sid in by_id}
        in_degree: dict[str, int] = {}

        for spec in step_list:
            sid = spec.step_id
            seen_deps: set[str] = set()
            for dep in spec.depends_on:
                if dep == sid:
                    raise DAGValidationError(f"Self-dependency detected on step {sid!r}")
                if dep in seen_deps:
                    raise DAGValidationError(f"Duplicate dependency {dep!r} on step {sid!r}")
                if dep not in by_id:
                    raise DAGValidationError(f"Step {sid!r} depends on unknown step {dep!r}")
                seen_deps.add(dep)
                dependents_lists[dep].append(sid)
            deps_map[sid] = spec.depends_on
            in_degree[sid] = len(spec.depends_on)

        dependents_map = {sid: tuple(children) for sid, children in dependents_lists.items()}

        # Canonical, permutation-invariant wave order keyed by (phase, step_id).
        def _sort_key(sid: str) -> tuple[str, str]:
            return (by_id[sid].phase, sid)

        ready = sorted((sid for sid, deg in in_degree.items() if deg == 0), key=_sort_key)
        waves: list[tuple[str, ...]] = []
        topo_ids: list[str] = []

        while ready:
            wave = tuple(ready)
            waves.append(wave)
            topo_ids.extend(wave)
            next_ready: list[str] = []
            for sid in wave:
                for child in dependents_map[sid]:
                    in_degree[child] -= 1
                    if in_degree[child] == 0:
                        next_ready.append(child)
            ready = sorted(next_ready, key=_sort_key)

        if len(topo_ids) != len(by_id):
            cycle = _find_cycle(dependents_map, [s.step_id for s in step_list])
            raise DAGValidationError(f"Cycle detected in build DAG: {' -> '.join(cycle)}")

        self._by_id: dict[str, StepSpec] = by_id
        self._deps: dict[str, tuple[str, ...]] = deps_map
        self._dependents: dict[str, tuple[str, ...]] = dependents_map
        self._topo_ids: tuple[str, ...] = tuple(topo_ids)
        self._topo_pos: dict[str, int] = {sid: pos for pos, sid in enumerate(self._topo_ids)}
        self._steps: tuple[StepSpec, ...] = tuple(by_id[sid] for sid in self._topo_ids)
        self._waves: tuple[tuple[str, ...], ...] = tuple(waves)
        self._artifact_to_step: Mapping[str, str] = MappingProxyType(artifact_owner)

    @property
    def steps(self) -> tuple[StepSpec, ...]:
        """All steps in canonical topological order."""
        return self._steps

    @property
    def step_ids(self) -> tuple[str, ...]:
        """All step identifiers in canonical topological order."""
        return self._topo_ids

    @property
    def execution_waves(self) -> tuple[tuple[str, ...], ...]:
        """Dependency-ordered waves; steps inside the same wave may execute concurrently."""
        return self._waves

    @property
    def artifact_to_step(self) -> Mapping[str, str]:
        """Read-only mapping from canonical artifact type to owning step identifier."""
        return self._artifact_to_step

    def get_step(self, step_id: str) -> StepSpec:
        try:
            return self._by_id[step_id]
        except KeyError as exc:
            raise KeyError(f"Unknown build step {step_id!r}") from exc

    def dependencies_of(self, step_id: str) -> tuple[str, ...]:
        self.get_step(step_id)
        return self._deps[step_id]

    def dependents_of(self, step_id: str) -> tuple[str, ...]:
        self.get_step(step_id)
        return self._dependents[step_id]

    def step_for_artifact(self, artifact_type: str) -> str:
        try:
            return self._artifact_to_step[artifact_type]
        except KeyError as exc:
            raise KeyError(f"No build step produces artifact {artifact_type!r}") from exc

    def _closure(self, seeds: Iterable[str], adjacency: Mapping[str, tuple[str, ...]]) -> tuple[str, ...]:
        visited: set[str] = set()
        queue: deque[str] = deque()
        for sid in seeds:
            self.get_step(sid)
            if sid not in visited:
                visited.add(sid)
                queue.append(sid)
        while queue:
            current = queue.popleft()
            for nxt in adjacency[current]:
                if nxt not in visited:
                    visited.add(nxt)
                    queue.append(nxt)
        return tuple(sorted(visited, key=self._topo_pos.__getitem__))

    def downstream_closure(self, roots: Iterable[str]) -> tuple[str, ...]:
        """Return ``roots`` plus all transitive dependents in topological order."""
        return self._closure(roots, self._dependents)

    def upstream_closure(self, targets: Iterable[str]) -> tuple[str, ...]:
        """Return ``targets`` plus all transitive dependencies in topological order."""
        return self._closure(targets, self._deps)

    def _induced_subgraph(self, selected: set[str]) -> BuildDAG:
        return BuildDAG(
            [
                StepSpec(
                    step_id=spec.step_id,
                    label=spec.label,
                    phase=spec.phase,
                    depends_on=tuple(dep for dep in spec.depends_on if dep in selected),
                    artifacts=spec.artifacts,
                )
                for spec in self._steps
                if spec.step_id in selected
            ]
        )

    def subgraph_for(self, roots: Iterable[str]) -> BuildDAG:
        """Return a validated DAG containing ``downstream_closure(roots)`` and internal edges only."""
        return self._induced_subgraph(set(self.downstream_closure(roots)))

    def execution_waves_for(self, step_ids: Iterable[str]) -> tuple[tuple[str, ...], ...]:
        """Compute waves over the induced subgraph of ``step_ids`` (pass a closed subset for reruns)."""
        selected: set[str] = set()
        for sid in step_ids:
            self.get_step(sid)
            selected.add(sid)
        return self._induced_subgraph(selected).execution_waves

    def validate_handlers(self, handlers: Mapping[str, StepHandler]) -> None:
        """Verify handler keys match this DAG exactly before execution starts."""
        expected = set(self._topo_ids)
        provided = set(handlers.keys())
        missing = sorted(expected - provided, key=self._topo_pos.__getitem__)
        extra = sorted(provided - expected)
        if missing or extra:
            parts: list[str] = []
            if missing:
                parts.append(f"missing handlers: {missing}")
            if extra:
                parts.append(f"unknown handlers: {extra}")
            raise DAGValidationError(f"Handler registry mismatch ({'; '.join(parts)})")


def build_default_dag() -> BuildDAG:
    """Construct the canonical TrialForge 7-phase study build DAG (DESIGN_DOC §4.3)."""
    s = StepId
    return BuildDAG(
        (
            StepSpec(s.INGEST_NORMALIZE, "Ingest & Normalize Protocol / Library", "1"),
            StepSpec(s.MATCH_LIBRARY, "Match Protocol Entities to Global Library", "2", (s.INGEST_NORMALIZE,)),
            StepSpec(
                s.ECRF_COLLATION,
                "Generate eCRF Specification & Collation List",
                "3",
                (s.MATCH_LIBRARY,),
                ("ecrf", "collation"),
            ),
            StepSpec(s.CDASH_ALIGNMENT, "Generate CDASH Metadata & Alignment", "4a", (s.ECRF_COLLATION,), ("cdash",)),
            StepSpec(
                s.DTA, "Generate Data Transfer Agreements", "4b", (s.INGEST_NORMALIZE, s.ECRF_COLLATION), ("dta",)
            ),
            StepSpec(s.DMP, "Generate Data Management Plan", "4c", (s.ECRF_COLLATION,), ("dmp",)),
            StepSpec(
                s.EDIT_CHECKS,
                "Generate Edit Checks & Test Cases",
                "5a",
                (s.ECRF_COLLATION, s.DMP),
                ("edit_checks",),
            ),
            StepSpec(s.REPORT_LIST, "Generate Data Review Report List", "5b", (s.DTA, s.DMP), ("report_list",)),
            StepSpec(
                s.SDTM_METADATA,
                "Generate SDTM Metadata & Trial Design",
                "6",
                (s.CDASH_ALIGNMENT, s.DTA, s.EDIT_CHECKS, s.REPORT_LIST),
                ("sdtm",),
            ),
            StepSpec(s.VERIFY_LINEAGE, "Cross-Artifact Verification & Lineage Audit", "7", (s.SDTM_METADATA,)),
        )
    )


DEFAULT_BUILD_DAG: BuildDAG = build_default_dag()
