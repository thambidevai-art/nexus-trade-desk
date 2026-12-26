"""Safe VPS deployment script for MT5 Unified Sniper (Windows Administrator session).

Workflow:
1. Validates all required repo source files exist.
2. Runs `python -m compileall -q -f local_node/` and aborts on any syntax error.
3. Validates all target directories exist (never silently creates wrong paths).
4. Backs up live target files into a timestamped backup folder BEFORE copying.
5. Copies allowlisted shared `local_node/*.py` files to BOTH Master and Receiver,
   Master-only `.py` files to Master ONLY, and `mql5/PositionManager_V10.mq5` to
   BOTH MT5 `MQL5\\Experts\\` directories.

Hard safety guarantees:
- NEVER touches live `.env`, `bot_state.json`, `swarm_ledger.csv`,
  `auto_traps.json`, `virtual_traps.json`, `decision_vault/`,
  `live_positions_cache.json`, or `macro_dossier.json`.
- NEVER launches `start_v10_receiver.bat` (or any daemon) from Administrator.
"""

from __future__ import annotations

import argparse
import datetime
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent
LOCAL_NODE_DIR = REPO_ROOT / "local_node"
EA_SOURCE = REPO_ROOT / "mql5" / "PositionManager_V10.mq5"

SHARED_PY_FILES = (
    "bookkeeper.py",
    "dashboard_ui.py",
    "execution.py",
    "logger.py",
    "risk_manager.py",
    "server.py",
    "watcher.py",
)

MASTER_ONLY_PY_FILES = (
    "autonomous_engine.py",
    "telegram_bridge.py",
)

PROTECTED_LIVE_NAMES = frozenset(
    {
        ".env",
        "bot_state.json",
        "swarm_ledger.csv",
        "auto_traps.json",
        "virtual_traps.json",
        "decision_vault",
        "live_positions_cache.json",
        "macro_dossier.json",
        "start_v10_master.bat",
        "start_v10_receiver.bat",
    }
)

DEFAULT_MASTER_DIR = Path(r"C:\MT5_Sniper_V10_Master")
DEFAULT_RECEIVER_DIR = Path(r"C:\MT5_Sniper_V10_Receiver")
DEFAULT_MASTER_EXPERTS_DIR = Path(
    r"C:\Users\Administrator\AppData\Roaming\MetaQuotes\Terminal"
    r"\DD0DD2E2D928BE723A6D245A160D3117\MQL5\Experts"
)
DEFAULT_RECEIVER_EXPERTS_DIR = Path(r"C:\MT5_Receiver_Terminal\MQL5\Experts")
DEFAULT_BACKUP_ROOT = Path(r"C:\MT5_Sniper_Backups")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Safely deploy MT5 Unified Sniper code from repo to live VPS directories."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Run compileall and path checks and print planned backups/copies without writing.",
    )
    parser.add_argument(
        "--master-dir",
        type=Path,
        default=DEFAULT_MASTER_DIR,
        help=f"Master live directory (default: {DEFAULT_MASTER_DIR})",
    )
    parser.add_argument(
        "--receiver-dir",
        type=Path,
        default=DEFAULT_RECEIVER_DIR,
        help=f"Receiver live directory (default: {DEFAULT_RECEIVER_DIR})",
    )
    parser.add_argument(
        "--master-experts",
        type=Path,
        default=DEFAULT_MASTER_EXPERTS_DIR,
        help=f"Administrator Equiti MT5 MQL5\\Experts directory (default: {DEFAULT_MASTER_EXPERTS_DIR})",
    )
    parser.add_argument(
        "--receiver-experts",
        type=Path,
        default=DEFAULT_RECEIVER_EXPERTS_DIR,
        help=f"Thambi Receiver MT5 MQL5\\Experts directory (default: {DEFAULT_RECEIVER_EXPERTS_DIR})",
    )
    parser.add_argument(
        "--backup-root",
        type=Path,
        default=DEFAULT_BACKUP_ROOT,
        help=f"Root directory for timestamped pre-deploy backups (default: {DEFAULT_BACKUP_ROOT})",
    )
    return parser.parse_args(argv)


def validate_sources() -> None:
    missing: list[Path] = []
    for filename in (*SHARED_PY_FILES, *MASTER_ONLY_PY_FILES):
        if filename in PROTECTED_LIVE_NAMES:
            raise RuntimeError(f"Safety violation: {filename} is in PROTECTED_LIVE_NAMES")
        src = LOCAL_NODE_DIR / filename
        if not src.is_file():
            missing.append(src)
    if not EA_SOURCE.is_file():
        missing.append(EA_SOURCE)
    if missing:
        joined = "\n  - ".join(str(p) for p in missing)
        raise FileNotFoundError(f"Missing required repo source file(s):\n  - {joined}")


def compile_check_local_node() -> None:
    print(f"[1/4] Running syntax compilation check on {LOCAL_NODE_DIR} ...")
    cmd = [sys.executable, "-m", "compileall", "-q", "-f", str(LOCAL_NODE_DIR)]
    res = subprocess.run(cmd, check=False)
    if res.returncode != 0:
        raise RuntimeError(
            f"python -m compileall failed with exit code {res.returncode}. Aborting deploy."
        )
    print("      OK: local_node/*.py compiled cleanly.")


def validate_targets(
    master_dir: Path,
    receiver_dir: Path,
    master_experts: Path,
    receiver_experts: Path,
) -> None:
    targets = [
        ("Master dir", master_dir),
        ("Receiver dir", receiver_dir),
        ("Master MT5 Experts dir", master_experts),
        ("Receiver MT5 Experts dir", receiver_experts),
    ]
    missing = [(label, path) for label, path in targets if not path.is_dir()]
    if missing:
        details = "\n  - ".join(f"{label}: {path}" for label, path in missing)
        raise FileNotFoundError(
            "Target directory check failed (refusing to create missing live directories):\n"
            f"  - {details}"
        )


def build_copy_plan(
    master_dir: Path,
    receiver_dir: Path,
    master_experts: Path,
    receiver_experts: Path,
) -> list[tuple[str, Path, Path]]:
    """Return list of (backup_bucket, source_path, destination_path)."""
    plan: list[tuple[str, Path, Path]] = []

    for filename in SHARED_PY_FILES:
        src = LOCAL_NODE_DIR / filename
        plan.append(("Master", src, master_dir / filename))
        plan.append(("Receiver", src, receiver_dir / filename))

    for filename in MASTER_ONLY_PY_FILES:
        src = LOCAL_NODE_DIR / filename
        plan.append(("Master", src, master_dir / filename))

    plan.append(("Experts_Master", EA_SOURCE, master_experts / EA_SOURCE.name))
    plan.append(("Experts_Receiver", EA_SOURCE, receiver_experts / EA_SOURCE.name))

    # Defensive guard: never allow any protected live file into the copy plan.
    for _, _, dst in plan:
        if dst.name.lower() in {n.lower() for n in PROTECTED_LIVE_NAMES}:
            raise RuntimeError(f"Blocked attempt to touch protected live file: {dst}")

    return plan


def backup_live_files(
    plan: list[tuple[str, Path, Path]],
    backup_dir: Path,
    dry_run: bool,
) -> int:
    print(f"[2/4] Backing up existing live files -> {backup_dir} ...")
    backed_up = 0
    for bucket, _, dst in plan:
        if dst.is_file():
            bkp_target = backup_dir / bucket / dst.name
            if dry_run:
                print(f"      [DRY-RUN BACKUP] {dst} -> {bkp_target}")
            else:
                bkp_target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(dst, bkp_target)
                print(f"      [BACKED UP] {dst} -> {bkp_target}")
            backed_up += 1
        else:
            print(f"      [SKIP BACKUP - NEW FILE] {dst} does not exist yet")
    return backed_up


def copy_files(plan: list[tuple[str, Path, Path]], dry_run: bool) -> int:
    print("[3/4] Deploying allowlisted files from repository ...")
    copied = 0
    for _, src, dst in plan:
        if dry_run:
            print(f"      [DRY-RUN COPY] {src} -> {dst}")
        else:
            shutil.copy2(src, dst)
            print(f"      [COPIED] {src.name} -> {dst}")
        copied += 1
    return copied


def print_post_deploy_summary(
    backup_dir: Path,
    backed_up: int,
    copied: int,
    dry_run: bool,
) -> None:
    mode = "DRY-RUN COMPLETE" if dry_run else "DEPLOY COMPLETE"
    print(f"\n[4/4] {mode}: {backed_up} live file(s) backed up, {copied} file(s) processed.")
    print("      Protected live state UNTOUCHED (.env, bot_state.json, swarm_ledger.csv,")
    print("      auto_traps.json, virtual_traps.json, decision_vault/).")
    if not dry_run:
        print(f"      Backup snapshot: {backup_dir}")
    print("\nNext manual steps (no daemons were auto-started):")
    print("  1. Compile PositionManager_V10.mq5 in MetaEditor (F7 -> 0 errors, 0 warnings)")
    print("     on BOTH Master (Equiti) and Receiver (Thambi) MT5 terminals.")
    print("  2. In Administrator session: restart Master via C:\\MT5_Sniper_V10_Master\\start_v10_master.bat")
    print("  3. Switch to Windows user Thambi session (NEVER Administrator) to restart")
    print("     Receiver via C:\\MT5_Sniper_V10_Receiver\\start_v10_receiver.bat")


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        validate_sources()
        compile_check_local_node()
        validate_targets(
            master_dir=args.master_dir,
            receiver_dir=args.receiver_dir,
            master_experts=args.master_experts,
            receiver_experts=args.receiver_experts,
        )
        plan = build_copy_plan(
            master_dir=args.master_dir,
            receiver_dir=args.receiver_dir,
            master_experts=args.master_experts,
            receiver_experts=args.receiver_experts,
        )
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_dir = args.backup_root / f"backup_{stamp}"
        backed_up = backup_live_files(plan, backup_dir, dry_run=args.dry_run)
        copied = copy_files(plan, dry_run=args.dry_run)
        print_post_deploy_summary(backup_dir, backed_up, copied, dry_run=args.dry_run)
        return 0
    except Exception as exc:
        print(f"\n[ERROR] Deployment aborted: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
