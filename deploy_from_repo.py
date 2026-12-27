"""[NEXUS] Safe single-node VPS deployment script (01-Repo -> 03-Staging -> 02-Live & 05-MT5).

Workflow:
1. Validates all required repo source files and protected-name guards.
2. Validates target directories exist (refuses to silently create missing live dirs).
3. In `--dry-run` mode: compiles `.py` sources in memory and prints planned actions
   with ZERO filesystem writes anywhere (no staging, backup, live, MT5, or log writes).
4. In real mode:
   - Clears stale files inside `03-Staging` and copies deployable assets there.
   - Runs `sys.executable -m compileall -q -f <staging>/local_node` and aborts on failure.
   - Backs up existing overwritten destination files into `04-Backups/pre-deploy/backup_<ts>`.
   - Promotes allowlisted `.py`, repo-managed `.bat` (excluding `start_v10_receiver.bat`
     and `*_local.bat`), missing `config/` files (or all when `--sync-config` is set),
     and the active MQL5 EA to `05-MT5/MQL5/Experts`.
   - Writes a BOM-free UTF-8 deploy log to `08-Logs/deploy/` when that directory exists.

Hard safety guarantees:
- NEVER touches live `.env`, `bot_state.json`, `watcher_state.json`, `auto_traps.json`,
  `virtual_traps.json`, `auto_circuit_state.json`, `ff_calendar_cache.json`,
  `swarm_ledger.csv`, `live_positions_cache.json`, `trailing_overrides.csv`,
  `ratchet_state.csv`, `macro_*.json`, `*_local.bat`, `decision_vault/`, or `.venv/`.
- NEVER auto-starts any daemon.
"""

from __future__ import annotations

import argparse
import datetime
import fnmatch
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent
LOCAL_NODE_DIR = REPO_ROOT / "local_node"
CONFIG_DIR = REPO_ROOT / "config"
PREFERRED_EA_SOURCE = REPO_ROOT / "mql5" / "NexusGuard_EA.mq5"
FALLBACK_EA_SOURCE = REPO_ROOT / "mql5" / "PositionManager_V10.mq5"

RETIRED_BAT_NAMES = frozenset({"start_v10_receiver.bat"})

PROTECTED_LIVE_NAMES = frozenset(
    {
        ".env",
        "bot_state.json",
        "watcher_state.json",
        "auto_traps.json",
        "virtual_traps.json",
        "auto_circuit_state.json",
        "ff_calendar_cache.json",
        "swarm_ledger.csv",
        "live_positions_cache.json",
        "trailing_overrides.csv",
        "ratchet_state.csv",
        "decision_vault",
        ".venv",
    }
)

PROTECTED_LIVE_PATTERNS = (
    "macro_*.json",
    "*_local.bat",
)

DEFAULT_LIVE_DIR = Path(r"C:\01-Nexus\02-Live")
DEFAULT_STAGING_DIR = Path(r"C:\01-Nexus\03-Staging")
DEFAULT_MT5_EXPERTS_DIR = Path(r"C:\01-Nexus\05-MT5\MQL5\Experts")
DEFAULT_BACKUP_ROOT = Path(r"C:\01-Nexus\04-Backups\pre-deploy")
DEFAULT_LOG_DIR = Path(r"C:\01-Nexus\08-Logs\deploy")


def is_protected_live_name(name: str) -> bool:
    low = name.lower()
    if low in {n.lower() for n in PROTECTED_LIVE_NAMES}:
        return True
    return any(fnmatch.fnmatch(low, pat.lower()) for pat in PROTECTED_LIVE_PATTERNS)


def resolve_ea_source(repo_root: Path = REPO_ROOT) -> tuple[Path, bool]:
    """Return (ea_path, is_legacy_fallback)."""
    preferred = repo_root / "mql5" / "NexusGuard_EA.mq5"
    if preferred.is_file():
        return preferred, False
    fallback = repo_root / "mql5" / "PositionManager_V10.mq5"
    if fallback.is_file():
        return fallback, True
    raise FileNotFoundError(
        f"No EA source found at {preferred} or fallback {fallback}."
    )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="[NEXUS] Safely deploy single-node code from 01-Repo via 03-Staging to 02-Live and 05-MT5."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate in memory and print planned staging, backups, and copies with zero disk writes.",
    )
    parser.add_argument(
        "--sync-config",
        action="store_true",
        help="Allow overwriting existing files under 02-Live\\config\\ (default preserves existing files).",
    )
    parser.add_argument(
        "--live-dir",
        type=Path,
        default=DEFAULT_LIVE_DIR,
        help=f"Live runtime directory (default: {DEFAULT_LIVE_DIR})",
    )
    parser.add_argument(
        "--staging-dir",
        type=Path,
        default=DEFAULT_STAGING_DIR,
        help=f"Pre-flight staging directory (default: {DEFAULT_STAGING_DIR})",
    )
    parser.add_argument(
        "--mt5-experts",
        type=Path,
        default=DEFAULT_MT5_EXPERTS_DIR,
        help=f"Portable MT5 MQL5\\Experts directory (default: {DEFAULT_MT5_EXPERTS_DIR})",
    )
    parser.add_argument(
        "--backup-root",
        type=Path,
        default=DEFAULT_BACKUP_ROOT,
        help=f"Root directory for timestamped pre-deploy backups (default: {DEFAULT_BACKUP_ROOT})",
    )
    parser.add_argument(
        "--log-dir",
        type=Path,
        default=DEFAULT_LOG_DIR,
        help=f"Deploy log directory (default: {DEFAULT_LOG_DIR})",
    )
    return parser.parse_args(argv)


class DeployLogger:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def log(self, message: str = "") -> None:
        print(message)
        self.lines.append(message)

    def write_log_file(self, log_dir: Path, stamp: str, dry_run: bool) -> Path | None:
        if dry_run:
            return None
        if not log_dir.is_dir():
            print(f"[NEXUS] [WARN] Deploy log dir missing ({log_dir}); skipping log file write.")
            return None
        log_path = log_dir / f"deploy_{stamp}.log"
        content = "\n".join(self.lines) + "\n"
        log_path.write_text(content, encoding="utf-8", newline="\n")
        return log_path


def collect_local_node_sources(local_node_dir: Path = LOCAL_NODE_DIR) -> tuple[list[Path], list[Path]]:
    if not local_node_dir.is_dir():
        raise FileNotFoundError(f"Missing local_node directory: {local_node_dir}")
    py_files: list[Path] = []
    bat_files: list[Path] = []
    for item in sorted(local_node_dir.iterdir(), key=lambda p: p.name.lower()):
        if not item.is_file():
            continue
        low = item.name.lower()
        if item.suffix.lower() == ".py":
            if is_protected_live_name(item.name):
                raise RuntimeError(f"Safety violation: protected name in local_node: {item.name}")
            py_files.append(item)
        elif item.suffix.lower() == ".bat":
            if low in RETIRED_BAT_NAMES or is_protected_live_name(item.name):
                continue
            bat_files.append(item)
    if not py_files:
        raise FileNotFoundError(f"No Python files found in {local_node_dir}")
    return py_files, bat_files


def build_copy_plan(
    live_dir: Path,
    staging_dir: Path,
    mt5_experts: Path,
    sync_config: bool = False,
    repo_root: Path = REPO_ROOT,
) -> tuple[list[tuple[str, Path, Path, Path]], list[Path], bool]:
    """Return (plan, preserved_configs, is_legacy_ea).

    Each plan entry is (backup_bucket, source_path, staged_path, destination_path).
    """
    local_node_dir = repo_root / "local_node"
    config_dir = repo_root / "config"
    py_files, bat_files = collect_local_node_sources(local_node_dir)
    ea_source, is_legacy_ea = resolve_ea_source(repo_root)

    plan: list[tuple[str, Path, Path, Path]] = []
    preserved_configs: list[Path] = []

    for src in (*py_files, *bat_files):
        staged = staging_dir / "local_node" / src.name
        dst = live_dir / src.name
        plan.append(("Live", src, staged, dst))

    if config_dir.is_dir():
        for src in sorted(config_dir.rglob("*"), key=lambda p: str(p).lower()):
            if not src.is_file() or is_protected_live_name(src.name):
                continue
            rel = src.relative_to(config_dir)
            if any(is_protected_live_name(part) for part in rel.parts):
                continue
            dst = live_dir / "config" / rel
            if dst.exists() and not sync_config:
                preserved_configs.append(dst)
                continue
            staged = staging_dir / "config" / rel
            bucket = f"Config/{rel.parent.as_posix()}" if rel.parent != Path(".") else "Config"
            plan.append((bucket, src, staged, dst))

    plan.append(("Experts", ea_source, staging_dir / "mql5" / ea_source.name, mt5_experts / ea_source.name))

    for _, _, _, dst in plan:
        if is_protected_live_name(dst.name):
            raise RuntimeError(f"Blocked attempt to touch protected live file: {dst}")

    return plan, preserved_configs, is_legacy_ea


def validate_targets(live_dir: Path, staging_dir: Path, mt5_experts: Path) -> None:
    targets = [
        ("Live dir (02-Live)", live_dir),
        ("Staging dir (03-Staging)", staging_dir),
        ("MT5 Experts dir (05-MT5)", mt5_experts),
    ]
    missing = [(label, path) for label, path in targets if not path.is_dir()]
    if missing:
        details = "\n  - ".join(f"{label}: {path}" for label, path in missing)
        raise FileNotFoundError(
            "Target directory check failed (refusing to create missing live directories):\n"
            f"  - {details}"
        )


def compile_check_in_memory(py_files: list[Path], logger: DeployLogger) -> None:
    logger.log(f"[NEXUS] [1/5] In-memory syntax check on {len(py_files)} repo .py file(s) (dry-run, zero writes) ...")
    for src in py_files:
        source_text = src.read_text(encoding="utf-8")
        compile(source_text, str(src), "exec")
    logger.log("        OK: all deployable .py sources parsed cleanly in memory.")


def clear_staging_dir(staging_dir: Path, logger: DeployLogger) -> int:
    removed = 0
    for child in list(staging_dir.iterdir()):
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink()
        removed += 1
    logger.log(f"[NEXUS] [1/5] Cleared {removed} stale item(s) from staging dir {staging_dir}.")
    return removed


def stage_files(
    plan: list[tuple[str, Path, Path, Path]],
    dry_run: bool,
    logger: DeployLogger,
) -> None:
    if dry_run:
        for _, src, staged, _ in plan:
            logger.log(f"        [DRY-RUN STAGE] {src} -> {staged}")
        return
    for _, src, staged, _ in plan:
        staged.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, staged)
    logger.log(f"        Staged {len(plan)} file(s) into pre-flight staging.")


def compile_check_staging(staging_dir: Path, logger: DeployLogger) -> None:
    staged_local_node = staging_dir / "local_node"
    logger.log(f"[NEXUS] [2/5] Running staging compileall via {sys.executable} on {staged_local_node} ...")
    cmd = [sys.executable, "-m", "compileall", "-q", "-f", str(staged_local_node)]
    res = subprocess.run(cmd, check=False)
    if res.returncode != 0:
        raise RuntimeError(
            f"Staging compileall failed with exit code {res.returncode}. Aborting before touching 02-Live."
        )
    logger.log("        OK: staged local_node/*.py compiled cleanly.")


def backup_live_files(
    plan: list[tuple[str, Path, Path, Path]],
    backup_dir: Path,
    dry_run: bool,
    logger: DeployLogger,
) -> int:
    logger.log(f"[NEXUS] [3/5] Pre-deploy backup target -> {backup_dir} ...")
    backed_up = 0
    for bucket, _, _, dst in plan:
        if dst.is_file():
            bkp_target = backup_dir / bucket / dst.name
            if dry_run:
                logger.log(f"        [DRY-RUN BACKUP] {dst} -> {bkp_target}")
            else:
                bkp_target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(dst, bkp_target)
                logger.log(f"        [BACKED UP] {dst} -> {bkp_target}")
            backed_up += 1
        else:
            logger.log(f"        [SKIP BACKUP - NEW FILE] {dst}")
    return backed_up


def promote_staged_files(
    plan: list[tuple[str, Path, Path, Path]],
    dry_run: bool,
    logger: DeployLogger,
) -> int:
    logger.log("[NEXUS] [4/5] Promoting files from staging to live targets ...")
    promoted = 0
    for _, src, staged, dst in plan:
        if dry_run:
            logger.log(f"        [DRY-RUN COPY] {staged} -> {dst} (from {src.name})")
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(staged, dst)
            logger.log(f"        [PROMOTED] {src.name} -> {dst}")
        promoted += 1
    return promoted


def print_post_deploy_summary(
    backup_dir: Path,
    backed_up: int,
    promoted: int,
    preserved_configs: list[Path],
    is_legacy_ea: bool,
    sync_config: bool,
    dry_run: bool,
    logger: DeployLogger,
) -> None:
    mode = "DRY-RUN COMPLETE (ZERO WRITES)" if dry_run else "DEPLOY COMPLETE"
    logger.log(f"\n[NEXUS] [5/5] {mode}: {backed_up} file(s) backed up, {promoted} promoted, {len(preserved_configs)} config file(s) preserved.")
    if preserved_configs and not sync_config:
        for cfg in preserved_configs:
            logger.log(f"        [PRESERVE CONFIG] Kept existing {cfg} (use --sync-config to overwrite)")
    if is_legacy_ea:
        logger.log("        [NOTICE] NexusGuard_EA.mq5 not found yet; using legacy PositionManager_V10.mq5 until Phase 2.")
    logger.log("        Protected live state untouched (.env, bot_state.json, watcher_state.json,")
    logger.log("        auto_traps.json, virtual_traps.json, auto_circuit_state.json, macro_*.json,")
    logger.log("        ff_calendar_cache.json, swarm_ledger.csv, trailing_overrides.csv,")
    logger.log("        ratchet_state.csv, decision_vault/, .venv/, *_local.bat).")
    if not dry_run:
        logger.log(f"        Backup snapshot: {backup_dir}")
    logger.log("\nNext manual steps (no daemons were auto-started):")
    ea_label = "PositionManager_V10.mq5" if is_legacy_ea else "NexusGuard_EA.mq5"
    logger.log(f"  1. Compile {ea_label} in MetaEditor (F7 -> 0 errors, 0 warnings) on C:\\01-Nexus\\05-MT5.")
    logger.log("  2. Restart Nexus single-node (:8022) from C:\\01-Nexus\\02-Live using 02-Live\\.venv\\Scripts\\python.exe.")


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    logger = DeployLogger()
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    try:
        validate_targets(
            live_dir=args.live_dir,
            staging_dir=args.staging_dir,
            mt5_experts=args.mt5_experts,
        )
        plan, preserved_configs, is_legacy_ea = build_copy_plan(
            live_dir=args.live_dir,
            staging_dir=args.staging_dir,
            mt5_experts=args.mt5_experts,
            sync_config=args.sync_config,
        )
        py_sources = [src for _, src, _, _ in plan if src.suffix.lower() == ".py"]
        backup_dir = args.backup_root / f"backup_{stamp}"

        if args.dry_run:
            compile_check_in_memory(py_sources, logger)
            logger.log(f"[NEXUS] [2/5] [DRY-RUN] Would clear stale items in {args.staging_dir} and stage {len(plan)} file(s).")
            stage_files(plan, dry_run=True, logger=logger)
        else:
            clear_staging_dir(args.staging_dir, logger)
            stage_files(plan, dry_run=False, logger=logger)
            compile_check_staging(args.staging_dir, logger)

        backed_up = backup_live_files(plan, backup_dir, dry_run=args.dry_run, logger=logger)
        promoted = promote_staged_files(plan, dry_run=args.dry_run, logger=logger)
        print_post_deploy_summary(
            backup_dir=backup_dir,
            backed_up=backed_up,
            promoted=promoted,
            preserved_configs=preserved_configs,
            is_legacy_ea=is_legacy_ea,
            sync_config=args.sync_config,
            dry_run=args.dry_run,
            logger=logger,
        )
        logger.write_log_file(args.log_dir, stamp, dry_run=args.dry_run)
        return 0
    except Exception as exc:
        msg = f"\n[NEXUS] [ERROR] Deployment aborted: {exc}"
        logger.log(msg)
        print(msg, file=sys.stderr)
        logger.write_log_file(args.log_dir, stamp, dry_run=args.dry_run)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
