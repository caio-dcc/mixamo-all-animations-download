"""Headless audit and sync tool for Coagula World and Mixamo animations.

Scans local FBX animations in D:\\Coagula\\Refinados and D:\\Coagula\\Brutos,
verifies references in Coagula World Blender build scripts, and optionally
queries the Mixamo REST API (headless, zero mouse/GUI) to download any
missing animations with real-time terminal progress logs.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

# Default Coagula World paths (HD D:\)
PROJECT_ROOT = Path(r"D:\Coagula\Coagula World")
BLENDER_TOOLS_DIR = PROJECT_ROOT / "tools" / "blender"
PUBLIC_ANIMS_DIR = PROJECT_ROOT / "public" / "assets" / "anims"
LOCAL_ANIM_ROOTS = [
    Path(r"D:\Coagula\Refinados"),
    Path(r"D:\Coagula\Brutos"),
]
DEFAULT_OUTPUT_DIR = Path(r"D:\Coagula\Refinados\animacoes\Mixamo_Sync")
DEFAULT_REPORT_PATH = PROJECT_ROOT / "scripts" / "mixamo_audit_report.json"
TOKEN_FILE = PROJECT_ROOT / "scripts" / ".mixamo_token"

MIXAMO_API_BASE = "https://www.mixamo.com/api/v1"
MIXAMO_API_KEY = "mixamo2"

# Matches quoted .fbx filenames inside Python scripts (avoids comment prose)
QUOTED_FBX_RE = re.compile(r"""['"]([^'"]+?\.fbx)['"]""", re.IGNORECASE)


def setup_logging(verbose: bool = False) -> logging.Logger:
    """Configure clean, timestamped terminal logging."""
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s | %(levelname)-7s | %(message)s",
        datefmt="%H:%M:%S",
        handlers=[logging.StreamHandler(sys.stdout)],
    )
    return logging.getLogger("mixamo_sync")


def normalize_name(name: str) -> str:
    """Normalize an animation filename or title for fuzzy-exact matching."""
    stem = Path(name).stem.lower()
    # Remove trailing copy suffixes like ' (2)' or '_1' only? Keep numbers if part of name,
    # strip separators to compare 'Standing Idle' == 'standing_idle' == 'standing-idle'.
    return re.sub(r"[^a-z0-9]+", "", stem)


def scan_local_animations(
    roots: list[Path], logger: logging.Logger
) -> tuple[dict[str, list[Path]], int]:
    """Index all .fbx files under the given local directories."""
    index: dict[str, list[Path]] = {}
    total_files = 0
    for root in roots:
        if not root.exists():
            logger.warning("Local root not found: %s", root)
            continue
        for path in root.rglob("*.fbx"):
            if path.is_file():
                total_files += 1
                key = normalize_name(path.name)
                index.setdefault(key, []).append(path)
    return index, total_files


def scan_project_references(
    blender_dir: Path, logger: logging.Logger
) -> list[str]:
    """Extract quoted .fbx filenames referenced by Coagula World Blender scripts."""
    refs: set[str] = set()
    if not blender_dir.exists():
        logger.warning("Blender tools directory not found: %s", blender_dir)
        return []
    for py_file in sorted(blender_dir.glob("*.py")):
        text = py_file.read_text(encoding="utf-8", errors="ignore")
        for match in QUOTED_FBX_RE.findall(text):
            filename = Path(match.strip()).name
            if filename.lower() != "*.fbx":
                refs.add(filename)
    return sorted(refs, key=str.lower)


class MixamoClient:
    """Minimal headless HTTP client for the Mixamo REST API."""

    def __init__(self, token: str, logger: logging.Logger) -> None:
        self.token = token.strip()
        if self.token.lower().startswith("bearer "):
            self.token = self.token[7:].strip()
        self.logger = logger

    def _request(
        self,
        method: str,
        url: str,
        payload: dict[str, Any] | None = None,
        retries: int = 4,
    ) -> Any:
        headers = {
            "Authorization": f"Bearer {self.token}",
            "X-Api-Key": MIXAMO_API_KEY,
            "Accept": "application/json",
            "User-Agent": "CoagulaWorld-HeadlessSync/1.0",
        }
        data: bytes | None = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"

        for attempt in range(1, retries + 1):
            req = urllib.request.Request(url, data=data, headers=headers, method=method)
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    raw = resp.read().decode("utf-8", errors="replace")
                    return json.loads(raw) if raw else {}
            except urllib.error.HTTPError as exc:
                if exc.code == 401:
                    raise RuntimeError(
                        "Mixamo returned 401 Unauthorized. Your Adobe Bearer token is invalid or expired."
                    ) from exc
                if exc.code in (429, 500, 502, 503, 504) and attempt < retries:
                    wait = 2 ** attempt
                    self.logger.warning(
                        "HTTP %d on %s (attempt %d/%d). Retrying in %ds...",
                        exc.code,
                        url,
                        attempt,
                        retries,
                        wait,
                    )
                    time.sleep(wait)
                    continue
                body = exc.read().decode("utf-8", errors="replace")[:300]
                raise RuntimeError(f"HTTP {exc.code} on {url}: {body}") from exc
            except urllib.error.URLError as exc:
                if attempt < retries:
                    wait = 2 ** attempt
                    self.logger.warning(
                        "Network error (%s) on %s. Retrying in %ds...",
                        exc.reason,
                        url,
                        wait,
                    )
                    time.sleep(wait)
                    continue
                raise RuntimeError(f"Network error on {url}: {exc.reason}") from exc
        return {}

    def get_primary_character_id(self) -> str:
        """Fetch user's primary Mixamo character ID (or fallback to X Bot / first)."""
        try:
            primary = self._request("GET", f"{MIXAMO_API_BASE}/characters/primary")
            if isinstance(primary, dict) and primary.get("primary_character_id"):
                return primary["primary_character_id"]
        except RuntimeError:
            pass
        data = self._request("GET", f"{MIXAMO_API_BASE}/characters")
        results = data if isinstance(data, list) else data.get("results", [])
        if not results:
            raise RuntimeError("No characters found in Mixamo account.")
        for char in results:
            name = (char.get("name") or "").lower()
            if "x bot" in name or "y bot" in name:
                return char.get("uuid") or char["id"]
        return results[0].get("uuid") or results[0]["id"]

    def list_all_motions(self) -> list[dict[str, Any]]:
        """Paginate through the entire Mixamo Motion & MotionPack catalog."""
        items: list[dict[str, Any]] = []
        page = 1
        limit = 96
        while True:
            query = urllib.parse.urlencode(
                {"page": page, "limit": limit, "type": "Motion,MotionPack"}
            )
            url = f"{MIXAMO_API_BASE}/products?{query}"
            data = self._request("GET", url)
            results = data.get("results", [])
            pagination = data.get("pagination", {})
            num_pages = pagination.get("num_pages", page)
            items.extend(results)
            self.logger.info(
                "Mixamo catalog page %d/%d fetched (%d items total)",
                page,
                num_pages,
                len(items),
            )
            if page >= num_pages or not results:
                break
            page += 1
        return items

    def export_and_download(
        self,
        product: dict[str, Any],
        character_id: str,
        dest_path: Path,
        fps: int = 30,
        with_skin: bool = False,
    ) -> None:
        """Trigger Mixamo FBX export job, poll until ready, and download file."""
        product_id = product["id"]
        product_name = product.get("name", product_id)

        details_url = (
            f"{MIXAMO_API_BASE}/products/{product_id}?similar=0&character_id={character_id}"
        )
        details = self._request("GET", details_url)
        gms_hash = details.get("details", {}).get("gms_hash")
        if not gms_hash:
            raise RuntimeError(f"Missing gms_hash for product '{product_name}' ({product_id}).")

        # Format gms_hash params as comma-separated values expected by Mixamo export
        if isinstance(gms_hash.get("params"), list):
            params_str = ",".join(str(p[1]) for p in gms_hash["params"])
            gms_hash = {**gms_hash, "params": params_str}

        export_payload = {
            "character_id": character_id,
            "gms_hash": [gms_hash],
            "preferences": {
                "format": "fbx7_2019",
                "skin": "true" if with_skin else "false",
                "fps": str(fps),
                "reducekf": "0",
            },
            "product_name": product_name,
            "type": product.get("type", "Motion"),
        }
        self._request("POST", f"{MIXAMO_API_BASE}/animations/export", payload=export_payload)

        monitor_url = f"{MIXAMO_API_BASE}/characters/{character_id}/monitor"
        download_url: str | None = None
        for _ in range(60):
            time.sleep(2)
            status_data = self._request("GET", monitor_url)
            status = status_data.get("status")
            if status == "completed":
                download_url = status_data.get("job_result")
                break
            if status == "failed":
                raise RuntimeError(f"Mixamo export failed for '{product_name}': {status_data}")

        if not download_url:
            raise RuntimeError(f"Timed out waiting for Mixamo export of '{product_name}'.")

        dest_path.parent.mkdir(parents=True, exist_ok=True)
        for dl_attempt in range(1, 5):
            try:
                req = urllib.request.Request(
                    download_url, headers={"User-Agent": "CoagulaWorld-HeadlessSync/1.0"}
                )
                with urllib.request.urlopen(req, timeout=120) as resp, dest_path.open("wb") as out:
                    while True:
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        out.write(chunk)
                return
            except (urllib.error.HTTPError, urllib.error.URLError) as exc:
                if dl_attempt < 4:
                    wait = 2 ** dl_attempt
                    self.logger.warning(
                        "Download error (%s) for '%s' (attempt %d/4). Retrying in %ds...",
                        exc,
                        product_name,
                        dl_attempt,
                        wait,
                    )
                    time.sleep(wait)
                    continue
                raise


def sanitize_filename(name: str) -> str:
    """Create a safe Windows filename from a Mixamo animation title."""
    cleaned = re.sub(r'[<>:"/\\|?*]+', "_", name).strip()
    return cleaned or "animation"


def resolve_token(cli_token: str | None) -> str | None:
    """Resolve Mixamo Bearer token from CLI arg, env var, or local token file."""
    if cli_token:
        return cli_token.strip()
    env_token = os.environ.get("MIXAMO_TOKEN")
    if env_token:
        return env_token.strip()
    if TOKEN_FILE.exists():
        content = TOKEN_FILE.read_text(encoding="utf-8").strip()
        if content:
            return content
    return None


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Headless audit and sync of Coagula World & Mixamo animations."
    )
    parser.add_argument(
        "--audit-only",
        action="store_true",
        help="Only audit local Coagula World animations without contacting Mixamo.",
    )
    parser.add_argument(
        "--token",
        help="Mixamo Adobe Bearer token (or set MIXAMO_TOKEN env var).",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help=f"Destination folder for downloaded animations (default: {DEFAULT_OUTPUT_DIR}).",
    )
    parser.add_argument(
        "--fps",
        type=int,
        default=30,
        choices=[24, 30, 60],
        help="Export FPS for Mixamo FBX downloads (default: 30).",
    )
    parser.add_argument(
        "--with-skin",
        action="store_true",
        help="Include character mesh skin in downloaded FBX (default: animation-only).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=0,
        help="Max number of missing animations to download in this run (0 = all).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Compare with Mixamo catalog and log missing items without downloading.",
    )
    parser.add_argument(
        "--report",
        type=Path,
        default=DEFAULT_REPORT_PATH,
        help=f"Path to save JSON audit report (default: {DEFAULT_REPORT_PATH}).",
    )
    parser.add_argument(
        "--keep-duplicates",
        action="store_true",
        help="Download all Mixamo variations with repeated names using _2, _3, etc. suffixes.",
    )
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging.")
    args = parser.parse_args()

    logger = setup_logging(args.verbose)
    logger.info("=== Coagula World x Mixamo Headless Animation Sync ===")

    # 1. Local audit
    logger.info("Scanning local FBX animations in D:\\Coagula\\Refinados and D:\\Coagula\\Brutos...")
    local_index, total_local_files = scan_local_animations(LOCAL_ANIM_ROOTS, logger)
    logger.info(
        "Found %d local .fbx files (%d unique normalized animation names).",
        total_local_files,
        len(local_index),
    )

    # 2. Blender script reference verification
    refs = scan_project_references(BLENDER_TOOLS_DIR, logger)
    missing_refs = [ref for ref in refs if normalize_name(ref) not in local_index]
    logger.info(
        "Checked %d .fbx references in Coagula World Blender scripts: %d present, %d missing.",
        len(refs),
        len(refs) - len(missing_refs),
        len(missing_refs),
    )
    for ref in missing_refs:
        logger.warning("  [MISSING IN PROJECT] %s", ref)

    # 3. GLB banks check
    glb_banks = sorted(p.name for p in PUBLIC_ANIMS_DIR.glob("*.glb")) if PUBLIC_ANIMS_DIR.exists() else []
    logger.info("Found %d compiled .glb animation banks in public/assets/anims.", len(glb_banks))

    report: dict[str, Any] = {
        "local_fbx_count": total_local_files,
        "local_unique_names": len(local_index),
        "project_references_count": len(refs),
        "missing_project_references": missing_refs,
        "glb_banks": glb_banks,
        "mixamo_catalog_count": 0,
        "missing_from_local": [],
        "downloaded": [],
        "errors": [],
    }

    if args.audit_only:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        logger.info("Audit-only mode complete. Report saved to %s", args.report)
        return 0

    token = resolve_token(args.token)
    if not token:
        logger.error(
            "No Mixamo Bearer token provided. Run with --audit-only, pass --token <TOKEN>, "
            "set MIXAMO_TOKEN env var, or save it in %s.",
            TOKEN_FILE,
        )
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        return 1

    # 4. Mixamo catalog check & headless download
    client = MixamoClient(token, logger)
    try:
        character_id = client.get_primary_character_id()
        logger.info("Using Mixamo character ID: %s", character_id)
        catalog = client.list_all_motions()
    except RuntimeError as exc:
        logger.error("Mixamo API error: %s", exc)
        return 1

    report["mixamo_catalog_count"] = len(catalog)
    motions_only = [m for m in catalog if m.get("type") == "Motion"]
    missing_mixamo = [
        m for m in motions_only if normalize_name(m.get("name", "")) not in local_index
    ]
    report["missing_from_local"] = [m.get("name") for m in missing_mixamo]

    logger.info(
        "Mixamo catalog: %d total entries (%d individual motions). %d already local, %d missing.",
        len(catalog),
        len(motions_only),
        len(motions_only) - len(missing_mixamo),
        len(missing_mixamo),
    )

    if args.dry_run or not missing_mixamo:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        logger.info("Dry-run or nothing to download. Report saved to %s", args.report)
        return 0

    targets = missing_mixamo[: args.limit] if args.limit > 0 else missing_mixamo
    total_targets = len(targets)
    logger.info("Starting headless download of %d missing animations into %s...", total_targets, args.output_dir)

    manifest_path = args.output_dir / "mixamo_manifest.json"
    manifest: dict[str, str] = {}
    if args.keep_duplicates and manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    claimed_files = set(manifest.values())

    def next_unique_dest(base_name: str) -> Path:
        candidate = f"{base_name}.fbx"
        if not (args.output_dir / candidate).exists() and candidate not in claimed_files:
            return args.output_dir / candidate
        suffix = 2
        while True:
            candidate = f"{base_name}_{suffix}.fbx"
            if not (args.output_dir / candidate).exists() and candidate not in claimed_files:
                return args.output_dir / candidate
            suffix += 1

    for idx, product in enumerate(targets, start=1):
        product_id = product["id"]
        name = product.get("name", product_id)
        safe_base = sanitize_filename(name)

        if args.keep_duplicates:
            if product_id in manifest and (args.output_dir / manifest[product_id]).exists():
                logger.info("[%d/%d] [SKIP] Already in manifest: %s", idx, total_targets, manifest[product_id])
                continue
            # Adopt existing base file if not yet claimed by another product_id
            base_file = f"{safe_base}.fbx"
            if (args.output_dir / base_file).exists() and base_file not in claimed_files:
                manifest[product_id] = base_file
                claimed_files.add(base_file)
                manifest_path.parent.mkdir(parents=True, exist_ok=True)
                manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
                logger.info("[%d/%d] [SKIP] Adopted existing: %s", idx, total_targets, base_file)
                continue
            dest = next_unique_dest(safe_base)
        else:
            dest = args.output_dir / f"{safe_base}.fbx"
            if dest.exists():
                logger.info("[%d/%d] [SKIP] Already exists: %s", idx, total_targets, dest.name)
                continue

        logger.info("[%d/%d] [DOWNLOADING] %s -> %s", idx, total_targets, name, dest.name)
        try:
            client.export_and_download(
                product=product,
                character_id=character_id,
                dest_path=dest,
                fps=args.fps,
                with_skin=args.with_skin,
            )
            report["downloaded"].append(str(dest))
            if args.keep_duplicates:
                manifest[product_id] = dest.name
                claimed_files.add(dest.name)
                manifest_path.parent.mkdir(parents=True, exist_ok=True)
                manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
            logger.info("[%d/%d] [OK] Saved %s", idx, total_targets, dest.name)
        except Exception as exc:  # noqa: BLE001
            err_msg = f"{name}: {exc}"
            report["errors"].append(err_msg)
            logger.error("[%d/%d] [ERROR] %s", idx, total_targets, err_msg)

    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    logger.info(
        "Sync finished: %d downloaded, %d errors. Report saved to %s",
        len(report["downloaded"]),
        len(report["errors"]),
        args.report,
    )
    return 0 if not report["errors"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
