"""Single source of truth for every canonical command name (CLI, MCP, extension).

Naming rules:
* R1 prefix -- CLI ``eprjphys <domain> <action>``; MCP ``eprjphys_<domain>_<action>``;
               JLC extension menu ids / registerFn ``eprjphys<Domain><Action>`` (camelCase).
* R2 blocklist -- no domain/action token equals a common library or platform command
                  (see :data:`BLOCKLIST`).
* R3 first letter -- domain initials are unique; action initials are unique per domain.
* R4 distinct -- across *all* tokens: no duplicates, no shared 3-letter prefix,
                 Levenshtein distance >= 3, and no token is a substring of another.
* R5 mapping -- tokens are lowercase ASCII letters only, so the MCP name maps to the CLI
                path by replacing ``_`` with a space.
* R6 single source -- every surface imports names from this module.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Literal

PREFIX: str = "eprjphys"

Surface = Literal["cli", "mcp"]

DOMAINS: Mapping[str, str] = MappingProxyType(
    {
        "workbench": "Connected EDA panels and private hardware workspaces",
        "board": "Board structure, local geometry and two-revision physics contrast",
        "chronicle": "Hardware revision store (content-addressed VCS)",
        "engine": "Local engine runtime metrics",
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
    }
)

# Dedicated top-level CLI transport & daemon lifecycle subcommands (`eprjphys mcp ...`,
# `eprjphys daemon ...`). Kept separate from `DOMAINS` because MCP/CLI transport terms
# (`mcp`, `stdio`, `daemon`, `start`, `stop`, `status`, `run`) are intentionally in BLOCKLIST.
CLI_TRANSPORT_COMMANDS: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        "mcp": ("stdio", "standalone", "serve-http"),
        "daemon": ("run", "start", "stop", "status", "drain"),
    }
)

# Extension-only domain (GUI panel); not part of the CLI/MCP domain table.
EXTENSION_ONLY_DOMAINS: Mapping[str, str] = MappingProxyType({})


@dataclass(frozen=True, slots=True)
class CommandName:
    domain: str
    action: str
    surfaces: frozenset[Surface]
    summary: str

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
    ),
    CommandName(
        "signal",
        "xtalk",
        _BOTH,
        "Scan edge and broadside NEXT/FEXT coupling. "
        "Config: profile, rise_ps, refine, threshold_pct, top_n.",
    ),
    CommandName(
        "signal",
        "exposure",
        _BOTH,
        "Rank interference around clock, switching and explicit source nets. "
        "Config: sources, radius_mm, profile, rise_ps, source_edges_ps, "
        "source_swings_mv, source_tones, refine, top_n.",
    ),
    CommandName(
        "signal",
        "tradeoff",
        _BOTH,
        "Batch compare differential sections. Config: pair [P,N], candidates "
        "[{width_mm,gap_mm}], target_ohm, max_span_mm, solver, top_n. Preview only.",
    ),
    CommandName(
        "board",
        "hazards",
        _BOTH,
        "Inspect pour necks, thin remnants, islands and same-net component bridges. "
        "Config: width_mm, internal_links [{ref,pins,evidence}], top_n.",
    ),
    CommandName(
        "signal", "netlist", _BOTH, "Export Touchstone and passive SPICE as a ZIP archive."
    ),
    CommandName("power", "pdntarget", _BOTH, "Compare each load impedance against a target mask."),
)

STANDARD_PROFILE = "standard"
PCB_PROFILE = "pcb-probes"
PCB_MCP_PATH = f"/mcp/{PCB_PROFILE}"

PAD_PROBES = (
    CommandName(
        "board",
        "neighborhood",
        _BOTH,
        "Inspect parts, pad pairs and local obstacles. Preview or verify moves and target poses.",
    ),
    CommandName(
        "power",
        "resistance",
        _BOTH,
        "Solve DC copper resistance and drop at explicit pads on saved boards.",
    ),
)

LIVE_COMMANDS = (
    CommandName(
        "workbench",
        "savepoint",
        _BOTH,
        "Commit a synchronized revision and CI settings, run gates, compare parent. "
        "Use after each saved layout change. expected_head is a commit ID or unborn.",
    ),
    CommandName(
        "workbench",
        "native",
        _BOTH,
        "Run host DRC on the selected PCB and return host_drc for gate verdict.",
    ),
    CommandName(
        "workbench",
        "peers",
        _BOTH,
        "List connected PCB panels and separately identify cached boards in this vault.",
    ),
    CommandName(
        "workbench",
        "current",
        _BOTH,
        "Read active project and PCB identity without implicitly exporting or committing.",
    ),
    CommandName(
        "workbench",
        "mirror",
        _BOTH,
        "Synchronize the selected live PCB to its private workspace without committing.",
    ),
    CommandName(
        "workbench",
        "directory",
        _BOTH,
        "Resolve a synchronized board, its private workspace, revision and lock state.",
    ),
    CommandName(
        "workbench",
        "zoom",
        _BOTH,
        "Focus the selected PCB canvas at x_mm, y_mm without editing geometry.",
    ),
    CommandName(
        "workbench",
        "focus",
        _BOTH,
        "Reveal a workspace in the connected EprjPhys panel.",
    ),
    CommandName(
        "workbench",
        "thresholds",
        _BOTH,
        "Read saved CI rules or current live panel overrides and limits.",
    ),
    CommandName(
        "workbench",
        "activity",
        _BOTH,
        "Page through recent physics analysis summaries for the synchronized board.",
    ),
    CommandName(
        "remedy",
        "meander",
        _BOTH,
        "Plan uniform-width differential or single-net length-matching meanders.",
    ),
    CommandName(
        "workbench",
        "equalize",
        _BOTH,
        "Apply length-matching meander patches and sync diff/equal-length rules in live EDA.",
    ),
    CommandName(
        "remedy",
        "anchors",
        _BOTH,
        "Plan constrained anchor-to-anchor trunk/branch routes, interval meanders, "
        "and optional DSN isolation.",
    ),
    CommandName(
        "workbench",
        "orchestrate",
        _BOTH,
        "Atomically apply locked anchor-span routes and interval meanders in live EDA.",
    ),
    CommandName(
        "gate",
        "scorecard",
        _BOTH,
        "Read CI status by commit, target and optional report ID.",
    ),
    CommandName(
        "gate",
        "findings",
        _BOTH,
        "Page through archived CI findings including coordinates, stage and severity.",
    ),
    CommandName(
        "gate",
        "regression",
        _BOTH,
        "Compare two CI reports, finding changes and metric differences.",
    ),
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
    ),
    CommandName("intent", "hydrate", _BOTH, "Import power trees and passive part models."),
    # kit
    CommandName("kit", "about", _CLI, "Print package version."),
    CommandName(
        "kit",
        "preflight",
        _BOTH,
        "Inspect solver stack and lceda-pro CLI availability.",
    ),
    CommandName(
        "kit",
        "calibrate",
        _BOTH,
        "Run built-in analytical vs FVM self-check benchmark.",
    ),
    CommandName(
        "kit",
        "durations",
        _CLI,
        "Aggregate or compare timing JSONL telemetry.",
    ),
    CommandName(
        "kit",
        "tools",
        _MCP,
        "Inspect, enable, disable, or reset active MCP session toolsets.",
    ),
    # board
    CommandName(
        "board",
        "sanity",
        _BOTH,
        "Parse and validate board structure and stackup.",
    ),
    CommandName(
        "board",
        "contrast",
        _BOTH,
        "Compare two board revisions for physics regressions.",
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
    ),
    CommandName(
        "intent",
        "glance",
        _MCP,
        "Read power-intent rails.",
    ),
    CommandName(
        "intent",
        "amend",
        _MCP,
        "Update power-intent rails.",
    ),
    # power
    CommandName(
        "power",
        "solve",
        _BOTH,
        "2.5D DC IR-drop, via, electro-thermal, and return-path analysis.",
    ),
    CommandName(
        "power",
        "triage",
        _BOTH,
        "Scan all power rails and rank worst-first.",
    ),
    CommandName(
        "power",
        "heatmap",
        _BOTH,
        "Render the offline HTML heatmap report.",
    ),
    CommandName("power", "viastudy", _BOTH, "Preview via current sharing and DC voltage drop."),
    CommandName("signal", "loopstudy", _BOTH, "Preview ground vias and decoupling changes."),
    CommandName(
        "signal",
        "coverage",
        _BOTH,
        "Geodesic return and pour stitching coverage.",
    ),
    CommandName("remedy", "stitch", _BOTH, "Plan four-step fanout and DRC-gated stitching."),
    # signal
    CommandName(
        "signal",
        "impedance",
        _BOTH,
        "Quasi-static Z0 / diff-pair impedance and skew scan.",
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
    ),
    CommandName(
        "remedy",
        "whatif",
        _MCP,
        "Virtual patch preview on an in-memory board copy.",
    ),
    CommandName(
        "remedy",
        "outcome",
        _MCP,
        "Before/after comparison of a patched board.",
    ),
    # macro
    CommandName(
        "macro",
        "launch",
        _BOTH,
        "Execute a declarative DAG plan.",
    ),
    CommandName(
        "macro",
        "recover",
        _BOTH,
        "Resume a DAG plan from its JSONL journal.",
    ),
    # engine
    CommandName(
        "engine",
        "metrics",
        _BOTH,
        "Execution history, timing, and runtime store statistics.",
    ),
    # chronicle
    CommandName(
        "chronicle",
        "genesis",
        _CLI,
        "Initialize a local hardware revision store.",
    ),
    CommandName(
        "chronicle",
        "overview",
        _BOTH,
        "Show branch, HEAD, locks, and dirty state.",
    ),
    CommandName(
        "chronicle",
        "snapshot",
        _BOTH,
        "Snapshot and record a board revision.",
    ),
    CommandName(
        "chronicle",
        "timeline",
        _BOTH,
        "Show the revision timeline.",
    ),
    CommandName(
        "chronicle",
        "lineage",
        _CLI,
        "List, create, or switch branches.",
    ),
    CommandName(
        "chronicle",
        "milestone",
        _CLI,
        "List or create release tags.",
    ),
    CommandName(
        "chronicle",
        "retrieve",
        _CLI,
        "Restore the exact board artifact of a ref.",
    ),
    CommandName(
        "chronicle",
        "claim",
        _BOTH,
        "Acquire an exclusive board lock lease.",
    ),
    CommandName(
        "chronicle",
        "vacate",
        _BOTH,
        "Release a board lock lease.",
    ),
    CommandName(
        "chronicle",
        "holders",
        _BOTH,
        "List active (or expired) board locks.",
    ),
    CommandName(
        "chronicle",
        "divergence",
        _BOTH,
        "Semantic + physics diff between two refs.",
    ),
    CommandName(
        "chronicle",
        "journal",
        _CLI,
        "Inspect the QoR & CI metric ledger.",
    ),
    # gate
    CommandName(
        "gate",
        "bootstrap",
        _CLI,
        "Scaffold eprjphys.yaml and CI workflow files.",
    ),
    CommandName(
        "gate",
        "verdict",
        _BOTH,
        "Run the multi-stage hardware CI signoff.",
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
    # unsafe
    CommandName(
        "unsafe",
        "kernel",
        _MCP,
        "Raw solver plugin invocation (opt-in).",
    ),
    CommandName(
        "unsafe",
        "edaapi",
        _MCP,
        "Policy-checked raw EDA API invocation (opt-in).",
    ),
)

# Extension menu actions (menu id == registerFn name).
EXTENSION_ACTIONS: tuple[tuple[str, str, str], ...] = (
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
        "analyze", "check", "compare",
        # Windows cmd / PowerShell default aliases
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


__all__ = [
    "BLOCKLIST",
    "BOARD_STUDIES",
    "CLI_TRANSPORT_COMMANDS",
    "COMMANDS",
    "CommandName",
    "DOMAINS",
    "EXTENSION_ACTIONS",
    "EXTENSION_ONLY_DOMAINS",
    "LIVE_COMMANDS",
    "PAD_PROBES",
    "PCB_MCP_PATH",
    "PCB_PROFILE",
    "PREFIX",
    "STANDARD_PROFILE",
    "extension_id",
    "iter_cli_commands",
    "iter_mcp_commands",
    "mcp_name",
    "tool",
]
