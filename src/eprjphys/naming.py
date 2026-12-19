"""Single source of truth for every interactive command name (CLI, MCP, extension).

Naming rules (enforced by ``tests/test_naming_policy.py``):

* R1 prefix   -- CLI ``eprjphys <domain> <action>``; MCP ``eprjphys_<domain>_<action>``;
                 JLC extension menu ids / registerFn ``eprjphys<Domain><Action>`` (camelCase).
* R2 blocklist -- no domain/action token equals a common library or platform command
                 (see :data:`BLOCKLIST`).
* R3 first letter -- domain initials are unique; action initials are unique per domain.
* R4 distinct  -- across *all* tokens: no duplicates, no shared 3-letter prefix,
                 Levenshtein distance >= 3, and no token is a substring of another.
* R5 mapping   -- tokens are lowercase ASCII letters only, so the MCP name maps to the CLI
                 path by replacing ``_`` with a space.
* R6 single source -- every surface imports names from this module.

Legacy names stay callable as hidden, deprecated aliases until 0.3.0.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Literal

PREFIX: str = "eprjphys"
LEGACY_REMOVAL_VERSION: str = "0.3.0"

Surface = Literal["cli", "mcp"]

DOMAINS: Mapping[str, str] = MappingProxyType(
    {
        "workbench": "Connected EDA panels and private hardware workspaces",
        "board": "Board structure, local geometry and two-revision physics contrast",
        "chronicle": "Hardware revision store (content-addressed VCS)",
        "engine": "Local engine service, daemon, and MCP channels",
        "gate": "Hardware CI signoff",
        "hallmark": "Implicit blind watermark weaving and verification",
        "intent": "power-intent.yaml drafting and editing",
        "kit": "Tool self-information and self-checks",
        "macro": "Declarative DAG design plans",
        "power": "Power integrity / electro-thermal analysis",
        "remedy": "Patch proposal and what-if preview",
        "signal": "Signal integrity",
        "telemetry": "Zero-PII usage telemetry, privacy settings, and export",
        "unsafe": "Opt-in raw escape hatches (hidden by default)",
        "xref": "Result references and handle resolution",
    }
)

# Extension-only domain (GUI panel); not part of the CLI/MCP domain table.
EXTENSION_ONLY_DOMAINS: Mapping[str, str] = MappingProxyType(
    {}
)


@dataclass(frozen=True, slots=True)
class CommandName:
    domain: str
    action: str
    surfaces: frozenset[Surface]
    summary: str
    legacy_cli: tuple[tuple[str, ...], ...] = ()
    legacy_mcp: tuple[str, ...] = ()

    @property
    def cli_path(self) -> tuple[str, str]:
        return (self.domain, self.action)

    @property
    def cli(self) -> str:
        return f"{PREFIX} {self.domain} {self.action}"

    @property
    def mcp(self) -> str:
        return mcp_name(self.domain, self.action)

    @property
    def on_cli(self) -> bool:
        return "cli" in self.surfaces

    @property
    def on_mcp(self) -> bool:
        return "mcp" in self.surfaces


_CLI = frozenset({"cli"})
_MCP = frozenset({"mcp"})
_BOTH = frozenset({"cli", "mcp"})


def mcp_name(domain: str, action: str) -> str:
    return f"{PREFIX}_{domain}_{action}"


def extension_id(domain: str, action: str) -> str:
    return f"{PREFIX}{domain.capitalize()}{action.capitalize()}"


BOARD_STUDIES = (
    CommandName("board", "readiness", _BOTH, "Audit missing stackup, interface and power inputs."),
    CommandName(
        "signal", "fabband", _BOTH, "Compare impedance tolerances and cross-section fields."
    ),
    CommandName(
        "signal",
        "waveform",
        _BOTH,
        "Analyze routed channels, TDR and PRBS7 eyes.",
        (("signal", "channel"),),
        ("eprjphys_signal_channel",),
    ),
    CommandName("signal", "xtalk", _BOTH,
                "Scan edge and broadside NEXT/FEXT coupling. "
                "Config: profile, rise_ps, refine, threshold_pct, top_n."),
    CommandName("signal", "exposure", _BOTH,
                "Rank interference around clock, switching and explicit source nets. "
                "Config: sources, radius_mm, profile, rise_ps, source_edges_ps, "
                "source_swings_mv, source_tones, refine, top_n."),
    CommandName("signal", "tradeoff", _BOTH,
                "Batch compare differential sections. Config: pair [P,N], candidates "
                "[{width_mm,gap_mm}], target_ohm, max_span_mm, solver, top_n. Preview only."),
    CommandName("board", "hazards", _BOTH,
                "Inspect pour necks, thin remnants, islands and same-net component bridges. "
                "Config: width_mm, internal_links [{ref,pins,evidence}], top_n."),
    CommandName(
        "signal", "netlist", _BOTH, "Export Touchstone and passive SPICE as a ZIP archive."
    ),
    CommandName("power", "pdntarget", _BOTH, "Compare each load impedance against a target mask."),
)

PCB_PROFILE = "pcb-probes"
PCB_MCP_PATH = f"/mcp/{PCB_PROFILE}"
PAD_PROBES = (
    CommandName(
        "board", "neighborhood", _BOTH,
        "Inspect parts, pad pairs and local obstacles. Preview or verify moves and target poses.",
    ),
    CommandName(
        "power", "resistance", _BOTH,
        "Solve DC copper resistance and drop at explicit pads on saved boards.",
    ),
)

LIVE_COMMANDS = (
    CommandName("workbench", "savepoint", _BOTH,
                "Commit a synchronized revision and CI settings, run gates, compare parent. "
                "Use after each saved layout change. expected_head is a commit ID or unborn."),
    CommandName("workbench", "native", _BOTH,
                "Run host DRC on the selected PCB and return host_drc for gate verdict."),
    CommandName("workbench", "peers", _BOTH,
                "List connected PCB panels and separately identify cached boards in this vault.",
                legacy_mcp=("eprjphys_session_list",)),
    CommandName("workbench", "current", _BOTH,
                "Read active project and PCB identity without implicitly exporting or committing.",
                legacy_mcp=("eprjphys_board_current",)),
    CommandName("workbench", "mirror", _BOTH,
                "Synchronize the selected live PCB to its private workspace without committing.",
                legacy_mcp=("eprjphys_board_sync",)),
    CommandName("workbench", "directory", _BOTH,
                "Resolve a synchronized board, its private workspace, revision and lock state.",
                legacy_mcp=("eprjphys_workspace_status",)),
    CommandName("workbench", "zoom", _BOTH,
                "Focus the selected PCB canvas at x_mm, y_mm without editing geometry.",
                legacy_mcp=("eprjphys_canvas_locate",)),
    CommandName("workbench", "focus", _BOTH,
                "Reveal a workspace in the connected EprjPhys panel.",
                legacy_mcp=("eprjphys_workspace_open",)),
    CommandName("workbench", "thresholds", _BOTH,
                "Read saved CI rules or current live panel overrides and limits.",
                legacy_mcp=("eprjphys_rules_read",)),
    CommandName("workbench", "activity", _BOTH,
                "Page through recent physics analysis summaries for the synchronized board.",
                legacy_mcp=("eprjphys_analysis_history",)),
    CommandName("remedy", "meander", _BOTH,
                "Plan uniform-width differential or single-net length-matching meanders."),
    CommandName("workbench", "equalize", _BOTH,
                "Apply length-matching meander patches and sync diff/equal-length rules in live EDA."),
    CommandName("remedy", "anchors", _BOTH,
                "Plan constrained anchor-to-anchor trunk/branch routes, interval meanders, and optional DSN isolation."),
    CommandName("workbench", "orchestrate", _BOTH,
                "Atomically apply locked anchor-span routes and interval meanders in live EDA."),
    CommandName("gate", "scorecard", _BOTH,
                "Read CI status by commit, target and optional report ID.",
                legacy_mcp=("eprjphys_gate_status",)),
    CommandName("gate", "findings", _BOTH,
                "Page through archived CI findings including coordinates, stage and severity."),
    CommandName("gate", "regression", _BOTH,
                "Compare two CI reports, finding changes and metric differences.",
                legacy_mcp=("eprjphys_gate_compare",)),
)

COMMANDS: tuple[CommandName, ...] = (
    *LIVE_COMMANDS,
    *BOARD_STUDIES,
    *PAD_PROBES,
    CommandName("power", "zprofile", _BOTH, "Sweep differential PDN impedance and load steps."),
    CommandName("power", "margins", _BOTH, "Check two-sided voltage tolerance budgets."),
    CommandName(
        "power",
        "crosstalk",
        _BOTH,
        "Analyze converter noise at signal receivers.",
        (("signal", "crosstalk"),),
        ("eprjphys_signal_crosstalk",),
    ),
    CommandName("intent", "hydrate", _BOTH, "Import power trees and passive part models."),
    # kit
    CommandName("kit", "about", _CLI, "Print package version.", (("version",),)),
    CommandName(
        "kit",
        "preflight",
        _BOTH,
        "Inspect solver stack and lceda-pro CLI availability.",
        (("doctor",),),
        ("eprjphys_doctor",),
    ),
    CommandName(
        "kit",
        "calibrate",
        _BOTH,
        "Run built-in analytical vs FVM self-check benchmark.",
        (("bench",),),
        ("eprjphys_self_benchmark",),
    ),
    CommandName(
        "kit",
        "durations",
        _CLI,
        "Aggregate or compare timing JSONL telemetry.",
        (("timing-diff",),),
    ),
    # board
    CommandName(
        "board",
        "sanity",
        _BOTH,
        "Parse and validate board structure and stackup.",
        (("validate",),),
        ("eprjphys_validate",),
    ),
    CommandName(
        "board",
        "contrast",
        _BOTH,
        "Compare two board revisions for physics regressions.",
        (("diff",),),
        ("eprjphys_board_diff",),
    ),
    CommandName(
        "board",
        "pinout",
        _BOTH,
        "Extract universal project schematic pinout and netlist.",
    ),
    CommandName(
        "board",
        "topology",
        _BOTH,
        "Extract power tree, clock tree, data-flow cascades, and pathway component counts.",
    ),
    # intent
    CommandName(
        "intent",
        "draft",
        _BOTH,
        "Draft an unconfirmed power-intent.yaml.",
        (("draft-intent",),),
        ("eprjphys_draft_intent",),
    ),
    CommandName(
        "intent",
        "glance",
        _MCP,
        "Read power-intent rails.",
        (),
        ("eprjphys_intent_get",),
    ),
    CommandName(
        "intent",
        "amend",
        _MCP,
        "Update power-intent rails.",
        (),
        ("eprjphys_intent_set",),
    ),
    # power
    CommandName(
        "power",
        "solve",
        _BOTH,
        "2.5D DC IR-drop, via, electro-thermal, and return-path analysis.",
        (("analyze",),),
        ("eprjphys_analyze",),
    ),
    CommandName(
        "power",
        "triage",
        _BOTH,
        "Scan all power rails and rank worst-first.",
        (("scan-rails",),),
        ("eprjphys_scan_rails",),
    ),
    CommandName(
        "power",
        "heatmap",
        _BOTH,
        "Render the offline HTML heatmap report.",
        (("report",),),
        ("eprjphys_report",),
    ),
    CommandName("power", "viastudy", _BOTH, "Preview via current sharing and DC voltage drop."),
    CommandName("signal", "loopstudy", _BOTH, "Preview ground vias and decoupling changes."),
    # signal/coverage is a public CLI and MCP contract. Keep channel as the
    # compatibility spelling for waveform to satisfy the per-domain initial rule.
    CommandName("signal", "coverage", _BOTH, "Geodesic return and pour stitching coverage.",
                (("remedy", "coverage"),), ("eprjphys_remedy_coverage",)),
    CommandName("remedy", "stitch", _BOTH, "Plan four-step fanout and DRC-gated stitching."),
    # signal
    CommandName(
        "signal",
        "impedance",
        _BOTH,
        "Quasi-static Z0 / diff-pair impedance and skew scan.",
        (("impedance",),),
        ("eprjphys_impedance",),
    ),
    CommandName(
        "signal",
        "gndnoise",
        _BOTH,
        "2.5D copper GND return current, plane resonance, and noise coupling scan.",
    ),
    # remedy
    CommandName(
        "remedy",
        "propose",
        _BOTH,
        "Propose (and optionally apply) DRC-gated patches.",
        (("patch",),),
        ("eprjphys_propose_patch",),
    ),
    CommandName(
        "remedy",
        "whatif",
        _MCP,
        "Virtual patch preview on an in-memory board copy.",
        (),
        ("eprjphys_what_if",),
    ),
    CommandName(
        "remedy",
        "outcome",
        _MCP,
        "Before/after comparison of a patched board.",
        (),
        ("eprjphys_compare",),
    ),
    # macro
    CommandName(
        "macro",
        "launch",
        _BOTH,
        "Execute a declarative DAG plan.",
        (("plan", "run"),),
        ("eprjphys_plan_run",),
    ),
    CommandName(
        "macro",
        "recover",
        _BOTH,
        "Resume a DAG plan from its JSONL journal.",
        (("plan", "resume"),),
        ("eprjphys_plan_resume",),
    ),
    # engine
    CommandName(
        "engine",
        "foreground",
        _CLI,
        "Run the HTTP bridge and MCP daemon in the foreground.",
        (("serve",),),
    ),
    CommandName(
        "engine",
        "ignite",
        _CLI,
        "Start the detached local daemon.",
        (("daemon", "start"),),
    ),
    CommandName("engine", "vitals", _CLI, "Probe local daemon status.", (("daemon", "status"),)),
    CommandName("engine", "park", _CLI, "Gracefully stop the local daemon.", (("daemon", "stop"),)),
    CommandName(
        "engine",
        "standalone",
        _CLI,
        "Run the in-process MCP stdio server.",
        (("mcp",),),
    ),
    CommandName(
        "engine",
        "tunnel",
        _CLI,
        "Run the MCP stdio proxy to the shared daemon.",
        (("mcp", "stdio"),),
    ),
    CommandName(
        "engine",
        "metrics",
        _MCP,
        "Execution history, timing, and store statistics.",
        (),
        ("eprjphys_diagnostics",),
    ),
    # chronicle
    CommandName(
        "chronicle",
        "genesis",
        _CLI,
        "Initialize a local hardware revision store.",
        (("vcs", "init"),),
    ),
    CommandName(
        "chronicle",
        "overview",
        _BOTH,
        "Show branch, HEAD, locks, and dirty state.",
        (("vcs", "status"),),
        ("eprjphys_vcs_status",),
    ),
    CommandName(
        "chronicle",
        "snapshot",
        _BOTH,
        "Snapshot and record a board revision.",
        (("vcs", "commit"),),
        ("eprjphys_vcs_commit",),
    ),
    CommandName(
        "chronicle",
        "timeline",
        _BOTH,
        "Show the revision timeline.",
        (("vcs", "log"),),
        ("eprjphys_vcs_log",),
    ),
    CommandName(
        "chronicle",
        "lineage",
        _CLI,
        "List, create, or switch branches.",
        (("vcs", "branch"),),
    ),
    CommandName(
        "chronicle",
        "milestone",
        _CLI,
        "List or create release tags.",
        (("vcs", "tag"),),
    ),
    CommandName(
        "chronicle",
        "retrieve",
        _CLI,
        "Restore the exact board artifact of a ref.",
        (("vcs", "checkout"),),
    ),
    CommandName(
        "chronicle",
        "claim",
        _BOTH,
        "Acquire an exclusive board lock lease.",
        (("vcs", "lock"),),
    ),
    CommandName(
        "chronicle",
        "vacate",
        _BOTH,
        "Release a board lock lease.",
        (("vcs", "unlock"),),
    ),
    CommandName(
        "chronicle",
        "holders",
        _BOTH,
        "List active (or expired) board locks.",
        (("vcs", "locks"),),
    ),
    CommandName(
        "chronicle",
        "divergence",
        _BOTH,
        "Semantic + physics diff between two refs.",
        (("vcs", "diff"),),
        ("eprjphys_vcs_diff",),
    ),
    CommandName(
        "chronicle",
        "journal",
        _CLI,
        "Inspect the QoR & CI metric ledger.",
        (("vcs", "ledger"),),
    ),
    # gate
    CommandName(
        "gate",
        "bootstrap",
        _CLI,
        "Scaffold eprjphys.yaml and CI workflow files.",
        (("ci", "init"),),
    ),
    CommandName(
        "gate",
        "verdict",
        _BOTH,
        "Run the multi-stage hardware CI signoff.",
        (("ci", "run"),),
        ("eprjphys_ci_run",),
    ),
    CommandName(
        "gate",
        "padcheck",
        _BOTH,
        "Run true-polygon pad, solder-mask dam, internal cutout, and body clearance checks.",
    ),
    CommandName(
        "gate",
        "dfm",
        _BOTH,
        "Run local copper DRC and JLCPCB DFM prechecks (D001-D014) "
        "with pour-coverage verification.",
    ),
    CommandName(
        "gate",
        "collision",
        _BOTH,
        "Run local 3D component-body OBJ mesh collision and float/sink height checks.",
    ),
    CommandName(
        "gate",
        "assertions",
        _BOTH,
        "Verify declarative placement/routing intents (pcb.review) and electrical design intents.",
    ),
    CommandName(
        "gate",
        "electrical",
        _BOTH,
        "Run schematic ERC, schematic-to-PCB pin parity netcheck, "
        "layout lint, and netlist audit bundle.",
    ),
    # hallmark
    CommandName(
        "hallmark",
        "weave",
        _BOTH,
        "Embed an implicit EPWM v1 watermark into an image, report, text, or archive.",
    ),
    CommandName(
        "hallmark",
        "extract",
        _BOTH,
        "Blindly detect, decode, and verify an EPWM v1 implicit watermark.",
    ),
    # telemetry
    CommandName(
        "telemetry",
        "summary",
        _BOTH,
        "Inspect local zero-PII telemetry rollup and spool status.",
    ),
    CommandName(
        "telemetry",
        "privacy",
        _BOTH,
        "Inspect or update telemetry consent and remote exporter configuration.",
    ),
    CommandName(
        "telemetry",
        "flush",
        _CLI,
        "Flush queued telemetry events to the configured remote backend.",
    ),
    CommandName(
        "telemetry",
        "dossier",
        _CLI,
        "Export an offline zero-PII telemetry analytics dossier.",
    ),
    # xref
    CommandName(
        "xref",
        "slice",
        _BOTH,
        "Read fields, columns or text from a local JSON document or an MCP result_ref.",
        (),
        ("eprjphys_result_read",),
    ),
    CommandName(
        "xref",
        "decode",
        _MCP,
        "Resolve a board_ref / patch_ref handle.",
        (),
        ("eprjphys_handle_resolve",),
    ),
    # unsafe
    CommandName(
        "unsafe",
        "kernel",
        _MCP,
        "Raw solver plugin invocation (opt-in).",
        (),
        ("eprjphys_raw_solver_invoke",),
    ),
    CommandName(
        "unsafe",
        "edaapi",
        _MCP,
        "Policy-checked raw EDA API invocation (opt-in).",
        (),
        ("eprjphys_raw_api_invoke",),
    ),
)

# Extension menu actions (menu id == registerFn name).
EXTENSION_ACTIONS: tuple[tuple[str, str, str], ...] = (
    # (domain, action, legacy registerFn)
    ("workbench", "reveal", "openPanel"),
)

BLOCKLIST: frozenset[str] = frozenset(
    {
        # git / svn / hg
        "add", "am", "annotate", "apply", "archive", "bisect", "blame", "branch", "bundle",
        "cat", "checkin", "checkout", "cherry", "clean", "cleanup", "clone", "commit",
        "config", "copy", "describe", "diff", "export", "fetch", "fsck", "gc", "grep", "import",
        "info", "init", "lock", "locks", "log", "merge", "mv", "notes", "pull", "push", "rebase",
        "reflog", "relocate", "remote", "reset", "resolve", "restore", "revert", "rm", "show",
        "stash", "status", "submodule", "switch", "tag", "unlock", "update", "upgrade",
        "worktree",
        # npm / pip / uv / cargo / go / runtimes
        "audit", "bench", "build", "cache", "ci", "doc", "doctor", "edit", "env", "exec",
        "explain", "fix", "fmt", "generate", "get", "help", "install", "link", "list", "login",
        "logout", "ls", "outdated", "pack", "ping", "prune", "publish", "run", "search",
        "set", "start", "stop", "sync", "test", "tool", "tree", "uninstall", "version", "vet",
        "view", "whoami", "node", "python", "pip", "npm", "npx", "uv", "uvx", "cargo", "go",
        # docker / kubectl / helm / terraform / vault / make
        "attach", "cp", "create", "delete", "deploy", "destroy", "events", "inspect",
        "kill", "lint", "load", "logs", "pause", "plan", "port", "proxy", "ps", "replace",
        "restart", "rollback", "rollout", "save", "scale", "scan", "serve", "stats", "taint",
        "template", "top", "validate", "verify", "wait", "watch", "vault", "make", "docker",
        "kubectl", "helm", "terraform", "compose", "daemon", "debug", "patch", "report",
        "analyze", "check", "compare", # Windows cmd / PowerShell default aliases
        "assoc", "call", "cd", "chdir", "cls", "color", "date", "del", "dir", "echo", "erase",
        "exit", "for", "goto", "if", "md", "mkdir", "mklink", "more", "move", "path", "popd",
        "pushd", "rd", "ren", "rename", "rmdir", "shift", "sort", "time", "title", "type",
        "ver", "vol", "where", "select", "measure", "group", "format", "tee", "write", "clear",
        "history", "sleep", "gcm", "gci", "gp", "sc", "sv", "iwr", "curl", "wget", "open",
        "shutdown", "tasklist", "taskkill",
        # POSIX coreutils / shell builtins
        "awk", "bg", "chmod", "chown", "cut", "dd", "df", "du", "fg", "file", "find",
        "free", "halt", "head", "host", "id", "ident", "jobs", "join", "less", "ln", "man",
        "mount", "nice", "paste", "perf", "read", "rev", "sed", "seq", "source", "split",
        "stat", "su", "sudo", "tail", "tar", "touch", "tr", "trap", "true", "false", "uniq",
        "uptime", "wc", "which", "who", "xargs", "yes", "zip", "unzip",
        # platform: lceda-pro CLI / MCP protocol / well-known standalone CLIs
        "drc", "convert", "initialize", "initialized", "notify", "mcp", "stdio",
        "delta", "ledger", "bat", "fd", "rg", "jq", "fzf", "depot", "chart", "hub", "gh",
    }
)


def iter_cli_commands() -> tuple[CommandName, ...]:
    return tuple(c for c in COMMANDS if c.on_cli)


def iter_mcp_commands() -> tuple[CommandName, ...]:
    return tuple(c for c in COMMANDS if c.on_mcp)


def _build_mcp_index() -> dict[tuple[str, str], str]:
    return {(c.domain, c.action): c.mcp for c in COMMANDS if c.on_mcp}


_MCP_BY_PATH: dict[tuple[str, str], str] = _build_mcp_index()


def tool(domain: str, action: str) -> str:
    """Return the canonical MCP tool name, failing loudly on unknown names."""
    try:
        return _MCP_BY_PATH[(domain, action)]
    except KeyError as exc:  # pragma: no cover - programming error guard
        raise KeyError(f"Unknown MCP command {domain}.{action}") from exc


LEGACY_MCP_ALIASES: Mapping[str, str] = MappingProxyType(
    {old: c.mcp for c in COMMANDS for old in c.legacy_mcp}
)

LEGACY_CLI_ALIASES: Mapping[tuple[str, ...], tuple[str, str]] = MappingProxyType(
    {old: c.cli_path for c in COMMANDS for old in c.legacy_cli}
)

# eprjphys_vcs_lock(action=...) was split into three tools.
LEGACY_LOCK_TOOL: str = "eprjphys_vcs_lock"
LEGACY_LOCK_ACTIONS: Mapping[str, str] = MappingProxyType(
    {
        "acquire": mcp_name("chronicle", "claim"),
        "release": mcp_name("chronicle", "vacate"),
        "list": mcp_name("chronicle", "holders"),
    }
)
LOCK_TOOL_ACTIONS: Mapping[str, str] = MappingProxyType(
    {new: action for action, new in LEGACY_LOCK_ACTIONS.items()}
)

ALL_LEGACY_MCP_NAMES: frozenset[str] = frozenset({*LEGACY_MCP_ALIASES, LEGACY_LOCK_TOOL})


def canonical_mcp_name(name: str) -> str:
    """Map a legacy MCP name to its canonical name (argument-independent best effort)."""
    if name == LEGACY_LOCK_TOOL:
        return LEGACY_LOCK_ACTIONS["list"]
    return LEGACY_MCP_ALIASES.get(name, name)


def resolve_mcp_alias(
    name: str, arguments: Mapping[str, Any] | None
) -> tuple[str, dict[str, Any], str | None]:
    """Return ``(canonical_name, arguments, legacy_name_or_None)``.

    ``eprjphys_vcs_lock`` is routed by its ``action`` argument, which is then dropped.
    """
    args = dict(arguments) if isinstance(arguments, Mapping) else {}
    if name == LEGACY_LOCK_TOOL:
        action = str(args.pop("action", "list"))
        target = LEGACY_LOCK_ACTIONS.get(action)
        if target is None:
            # Keep the legacy name so schema validation reports the bad value.
            args["action"] = action
            return name, args, None
        return target, args, name
    new = LEGACY_MCP_ALIASES.get(name)
    if new is None:
        return name, args, None
    return new, args, name


def rewrite_legacy_argv(argv: list[str]) -> tuple[list[str], tuple[str, ...] | None]:
    """Rewrite a legacy CLI path (longest match first) to the canonical domain/action path.

    Global options placed before the command (e.g. ``--pretty``) are preserved.
    Returns ``(new_argv, legacy_path_or_None)``.
    """
    lead: list[str] = []
    idx = 0
    while idx < len(argv) and argv[idx].startswith("-"):
        lead.append(argv[idx])
        idx += 1
    rest = argv[idx:]
    if tuple(rest[:2]) in LEGACY_CLI_ALIASES and rest[0] in DOMAINS:
        new_path = LEGACY_CLI_ALIASES[tuple(rest[:2])]
        return [*lead, *new_path, *rest[2:]], None
    if rest and rest[0] in DOMAINS:
        return list(argv), None
    for old in sorted(LEGACY_CLI_ALIASES, key=len, reverse=True):
        if tuple(rest[: len(old)]) == old:
            new = LEGACY_CLI_ALIASES[old]
            return [*lead, *new, *rest[len(old):]], old
    return list(argv), None


__all__ = [
    "ALL_LEGACY_MCP_NAMES",
    "BLOCKLIST",
    "COMMANDS",
    "CommandName",
    "DOMAINS",
    "EXTENSION_ACTIONS",
    "EXTENSION_ONLY_DOMAINS",
    "LEGACY_CLI_ALIASES",
    "LEGACY_LOCK_ACTIONS",
    "LEGACY_LOCK_TOOL",
    "LEGACY_MCP_ALIASES",
    "LEGACY_REMOVAL_VERSION",
    "LOCK_TOOL_ACTIONS",
    "PAD_PROBES",
    "PCB_PROFILE",
    "PCB_MCP_PATH",
    "PREFIX",
    "canonical_mcp_name",
    "extension_id",
    "iter_cli_commands",
    "iter_mcp_commands",
    "mcp_name",
    "resolve_mcp_alias",
    "rewrite_legacy_argv",
    "tool",
]
