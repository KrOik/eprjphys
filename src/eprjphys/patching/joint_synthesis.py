"""Joint physical synthesis with conservative targets, full rebuild and gated landing."""

from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace

import numpy as np

from eprjphys.core.envelope import canonical_json_fingerprint
from eprjphys.core.intent import PowerIntent
from eprjphys.core.ir import BoardGeometry
from eprjphys.core.telemetry import get_telemetry_tracker
from eprjphys.patching.generator import PatchConstraints
from eprjphys.patching.joint_candidates import CandidatePool
from eprjphys.patching.joint_evidence import add_evidence, mounting_evidence
from eprjphys.patching.joint_search import Search, validate_config
from eprjphys.patching.joint_transaction import snapshot, transact
from eprjphys.patching.models import AdditivePatch, PatchKind
from eprjphys.solvers.field_operator import RebuildRequiredError
from eprjphys.solvers.joint_fields import JointFields


@dataclass(frozen=True, slots=True)
class JointPlan:
    """Verified, inert revision. Commit requires a live board reader and an explicit gate."""

    board: BoardGeometry
    patches: tuple[AdditivePatch, ...]
    constraints: PatchConstraints
    source_fingerprint: str
    patch_fingerprint: str
    report: dict

    def commit(self, gate, read_board, *, deadline=None):
        if snapshot(self.board) != self.source_fingerprint:
            raise ValueError("Source board changed since synthesis.")
        if canonical_json_fingerprint([asdict(p) for p in self.patches]) != self.patch_fingerprint:
            raise ValueError("Patch batch changed since synthesis.")
        if gate is None or not callable(read_board):
            raise ValueError("Provide a gate and live board readback.")
        return transact(
            self.board,
            self.patches,
            self.constraints,
            gate=gate,
            read_board=read_board,
            deadline=deadline,
        )[0]

    def updated_intent(self, intent=None):
        return updated_bom_intent(intent, self.patches)


def updated_bom_intent(intent, patches):
    """Bind only applied substitutions, clearing inherited at-bias values at those sites."""
    parts = {
        p.params["refdes"]: p.params["model_spec"] for p in patches if p.kind == PatchKind.FIT_MLCC
    }
    if not parts:
        return intent
    old = intent or PowerIntent()
    models = dict(old.models or {})
    models["capacitors"] = {**models.get("capacitors", {}), **parts}
    return replace(
        old, models=models, c_at_bias={k: v for k, v in old.c_at_bias.items() if k not in parts}
    )


def _max_error(a, b):
    x, y = np.asarray(a), np.asarray(b)
    if x.shape != y.shape:
        raise RebuildRequiredError("Independent verification changed the port set.")
    return float(np.max(abs(x - y), initial=0.0))


def _verify(fields, patched, patches, config, intent, trial):
    """Once per winner, build an independent grid and factor all reference systems afresh."""
    if not patches:
        return dict(status="unchanged"), None
    direct = dict(config)
    if fields.ac:
        direct["ac"] = {**direct.get("ac", {}), "sweep_solver": "direct"}
    fresh = JointFields(
        patched, fields.terminals, direct, intent=updated_bom_intent(intent, patches)
    )
    check = fresh.evaluate(curves=True, sharing=True)
    errors = dict(
        drop_mv=abs(check.drop_mv - trial.drop_mv),
        loss_w=abs(check.summary()["loss_w"] - trial.summary()["loss_w"]),
    )
    for net, row in trial.dc.items():
        # The IR appends new holes before any synthesized THT pad barrels.
        original = len(fields.board.vias_on_net(net))
        prior = [a for _, _, a in row.existing_via_peak_a]
        actual = [a for _, _, a in check.dc[net].existing_via_peak_a]
        expected = prior[:original] + list(row.added_via_peak_a) + prior[original:]
        errors["barrel_a"] = max(errors.get("barrel_a", 0.0), _max_error(expected, actual))
        errors["net_drop_mv"] = max(
            errors.get("net_drop_mv", 0.0), abs(check.dc[net].updated_drop_mv - row.updated_drop_mv)
        )
    if trial.ac:
        if (
            trial.ac.aggressor_ids != check.ac.aggressor_ids
            or trial.ac.victim_ids != check.ac.victim_ids
        ):
            raise RebuildRequiredError("Independent verification changed port bindings.")
        # Full rebuild renumbers vias after appending the ECO and through-pads.
        # Compare per-net distributions in addition to all complex port values.
        for net in trial.ac.via_peak_a_per_amp.keys() | check.ac.via_peak_a_per_amp.keys():
            expected = sorted(trial.ac.via_peak_a_per_amp.get(net, {}).values())
            actual = sorted(check.ac.via_peak_a_per_amp.get(net, {}).values())
            errors["ac_barrel_a_per_amp"] = max(
                errors.get("ac_barrel_a_per_amp", 0.0), _max_error(expected, actual)
            )
        errors["loop_ohm"] = _max_error(trial.ac.updated_loop_ohm, check.ac.updated_loop_ohm)
        errors["transfer_ohm"] = _max_error(
            trial.ac.updated_transfer_ohm, check.ac.updated_transfer_ohm
        )
    if "pdn" in trial.bands:
        errors["pdn_ohm"] = _max_error(trial.bands["pdn"]["z_ohm"], check.bands["pdn"]["z_ohm"])
    if any(not np.isfinite(x) or x >= 1e-7 for x in errors.values()):
        raise RebuildRequiredError(f"Joint verification outside fixed-grid tolerance: {errors}")
    return dict(
        status="passed", max_absolute_errors=errors, direct_residual=check.summary()["residual"]
    ), mounting_evidence(fresh)


def _redistribution(previous, updated):
    out = {}
    for net, values in updated.items():
        old = previous.get(net, {})
        out[net] = [
            dict(
                via_id=k,
                before_a=old.get(k, 0.0),
                after_a=v,
                delta_a=v - old.get(k, 0.0),
                added=k not in old,
            )
            for k, v in values.items()
        ]
    return out


def _step(search, selection, old, new):
    a, b = old.summary(), new.summary()
    i = selection[-1]
    score = search.score(selection)
    gain = search.score(selection[:-1])[2] - score[2]
    single = search.score((i,))
    return dict(
        step=len(selection),
        patch_id=search.items[i].patch.patch_id,
        saved_mv=old.drop_mv - new.drop_mv,
        cumulative_saved_mv=search.base["drop_mv"] - new.drop_mv,
        objective_gain=gain,
        synergy_vs_singleton=(
            gain - (search.score(())[2] - single[2]) if single is not None else None
        ),
        saved_peak_ohm={name: a[name]["peak_ohm"] - b[name]["peak_ohm"] for name in new.bands},
        current_redistribution=_redistribution(old.currents, new.currents),
        ac_peak_redistribution_per_amp=(
            _redistribution(old.ac.via_peak_a_per_amp, new.ac.via_peak_a_per_amp) if new.ac else {}
        ),
        max_target_excess=score[0],
        after=b,
    )


@contextmanager
def _stage(event):
    """One event per logical phase, never per candidate or frequency."""
    tracker = get_telemetry_tracker()
    try:
        yield
    except Exception:
        tracker.track(event, surface="solver", status="error", error_code="JOINT_STAGE_FAILED")
        raise
    tracker.track(event, surface="solver", status="ok")


def _plan(board, terminals, config, intent):
    validate_config(config)
    with _stage("solver.joint_baseline"):
        fields = JointFields(board, terminals, config, intent=intent)
    with _stage("solver.joint_preflight"):
        pool = CandidatePool(fields, config)
    with _stage("solver.joint_search"):
        search = Search(fields, pool, config)
        choice, independent = search.solve()
    patches = tuple(pool.items[i].patch for i in choice)
    rehearsal, patched = transact(board, patches, pool.constraints)
    curves = config.get("include_curves", False)
    start = fields.evaluate(curves=curves, sharing=True)
    state = start
    path = []
    for step in range(1, len(choice) + 1):
        next_state = search.evaluate(choice[:step], sharing=True)
        path.append(_step(search, choice[:step], state, next_state))
        state = next_state
    verified = search.evaluate(choice, curves=True, sharing=True)
    with _stage("solver.joint_verify"):
        verification, mounting = _verify(fields, patched, patches, config, intent, verified)
    after = (verified if curves else state).summary()
    score = search.score(choice)
    targets = config.get("targets", {})
    counts = Counter(pool.items[i].slot for i in choice)
    certified = search.exact and not search.rejected
    comparison = None
    if independent is not None:
        other = search.evaluate(independent)
        comparison = dict(
            patch_ids=[pool.items[i].patch.patch_id for i in independent],
            after=other.summary(),
            extra_saved_mv=other.drop_mv - verified.drop_mv,
            objective_gain=search.score(independent)[2] - score[2],
        )
    result = dict(
        ok=True,
        mode="joint_synthesis",
        net=fields.net,
        gnd_net=fields.ground,
        dx_mm=fields.dx,
        voltage_v=fields.volts,
        current_a=fields.amps,
        temp_c=fields.temp,
        source_refs=terminals[1],
        sink_refs=terminals[2],
        budget=search.budget,
        used={slot: counts[slot] for slot in search.budget},
        candidate_count=len(pool.items),
        candidate_kinds=dict(Counter(c.patch.kind.value for c in pool.items)),
        blocked=dict(pool.blocked),
        targets=targets,
        targets_met=score[0] == 0 if targets else None,
        max_target_excess=score[0],
        objective=score[2],
        baseline_objective=search.score(())[2],
        baseline=start.summary(),
        after=after,
        saved_mv=start.drop_mv - verified.drop_mv,
        patches=[asdict(p) for p in patches],
        steps=path,
        independent_top_k=comparison,
        search=dict(
            method="sequential_woodbury_greedy_swap",
            scope="generated_candidates",
            shortlisted=pool.shortlisted,
            evaluated_sets=len(search.cache),
            swap_refinements=search.swap_count,
            certified_optimum=certified,
            certified_minimum=bool(targets and certified and score[0] == 0),
            unsupported_sets=dict(search.rejected),
            **fields.cache_stats(),
        ),
        assumptions=dict(
            via_source=(
                "explicit"
                if "vias" in config.get("candidates", {})
                else config.get("via_source", "field")
            ),
            dc_nets=list(fields.dc),
            dc_metric="sum_of_max_drops",
            ac_model="ground_and_exported_power_pours" if fields.ac else None,
            pdn_model="load_pad_series_rlc_spreading" if fields.pdn else None,
            mask_scope="sampled_frequencies",
            bom_scope="existing_routed_footprints",
            pdn_copper_r_ohm=(
                {
                    "before": start.summary()["loss_w"] / fields.amps**2,
                    "after": after["loss_w"] / fields.amps**2,
                }
                if fields.pdn
                else None
            ),
        ),
        verification=verification,
        transaction=rehearsal,
    )
    # Evidence annotations belong to the report only. Pin the original transaction payload.
    patch_fingerprint = canonical_json_fingerprint(result["patches"])
    add_evidence(result, search, mounting, intent, config)
    return JointPlan(
        board,
        patches,
        pool.constraints,
        rehearsal["source_fingerprint"],
        patch_fingerprint,
        result,
    )


def plan_joint_synthesis(board, terminals, config, *, intent=None):
    """Return an inert JointPlan; terminals are (net, sources, loads, volts, amperes)."""
    tracker = get_telemetry_tracker()
    try:
        result = _plan(board, terminals, config, intent)
    except Exception:
        tracker.track(
            "solver.joint_synthesis",
            surface="solver",
            status="error",
            error_code="JOINT_STUDY_FAILED",
        )
        raise
    tracker.track("solver.joint_synthesis", surface="solver", status="ok")
    return result
