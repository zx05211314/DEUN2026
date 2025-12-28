from __future__ import annotations

import json
import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.jobs_ui import paths as job_paths
from app.utils import output_contract, resolver
from app.utils.data_loaders import sanitize_book_name
from app.utils.normalize import NORMALIZATION_VERSION, load_metadata


MISSING_REASON_NOT_PLANNED = "NOT_PLANNED"
MISSING_REASON_PLANNED_BUT_MISSING = "PLANNED_BUT_MISSING"
MISSING_REASON_MANIFEST_MISSING = "MANIFEST_MISSING"
MISSING_REASON_MANIFEST_CORRUPT = "MANIFEST_CORRUPT"
MISSING_REASON_PERMISSION_DENIED = "PERMISSION_DENIED"
MISSING_REASON_STALE_MANIFEST = "STALE_MANIFEST"
MISSING_REASON_UNKNOWN = "UNKNOWN"
MISSING_REASON_CODES = {
    MISSING_REASON_NOT_PLANNED,
    MISSING_REASON_PLANNED_BUT_MISSING,
    MISSING_REASON_MANIFEST_MISSING,
    MISSING_REASON_MANIFEST_CORRUPT,
    MISSING_REASON_PERMISSION_DENIED,
    MISSING_REASON_STALE_MANIFEST,
    MISSING_REASON_UNKNOWN,
}

MANIFEST_MODE_BLOCKED = "BLOCKED_BY_MANIFEST"
MANIFEST_MODE_DEGRADED = "DEGRADED_FILE_BROWSER"

def _safe_read_json(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _read_json_with_error(path: Path) -> tuple[Dict[str, Any], Optional[str]]:
    if not path.exists():
        return {}, "missing"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return {}, f"invalid_json: {exc}"
    return (data if isinstance(data, dict) else {}), None


def _manifest_meta(path: Optional[Path]) -> Dict[str, Any]:
    if not path or not path.exists():
        return {}
    meta: Dict[str, Any] = {}
    try:
        meta["mtime"] = int(path.stat().st_mtime)
        digest = hashlib.sha256()
        digest.update(path.read_bytes())
        meta["sha256"] = f"sha256:{digest.hexdigest()}"
    except Exception:
        meta = {}
    return meta


def _coerce_list(value: Any) -> List[str]:
    if isinstance(value, list):
        return [str(item) for item in value if item]
    return []


def _required_from_metadata(metadata: Dict[str, Any]) -> List[str]:
    required = _coerce_list(metadata.get("required_artifacts"))
    if required:
        return required
    return list(output_contract.REQUIRED_ARTIFACTS.values())


def _required_from_manifest(manifest: Dict[str, Any]) -> List[str]:
    required = _coerce_list(manifest.get("required_artifacts"))
    if required:
        return required
    return []


def _derive_required_presence(
    *,
    required: List[str],
    run_manifest: Dict[str, Any],
    metadata: Dict[str, Any],
    book_root: Path,
    run_id: Optional[str],
) -> tuple[List[str], List[str]]:
    missing_required = _coerce_list(run_manifest.get("missing_required"))
    if missing_required:
        present_required = [name for name in required if name not in missing_required]
        return missing_required, present_required

    artifacts = run_manifest.get("artifacts")
    if isinstance(artifacts, list):
        present: List[str] = []
        missing: List[str] = []
        for entry in artifacts:
            if not isinstance(entry, dict):
                continue
            if not entry.get("required"):
                continue
            name = entry.get("filename") or entry.get("name") or entry.get("path")
            if not name:
                continue
            if entry.get("exists"):
                present.append(str(name))
            else:
                missing.append(str(name))
        if present or missing:
            return sorted(set(missing)), sorted(set(present))

    present = []
    missing = []
    for name in required:
        path = resolver.resolve_artifact(book_root, name, run_id=run_id)
        if path and path.exists():
            present.append(name)
        else:
            missing.append(name)
    return missing, present


def _has_manifest_marker(metadata: Dict[str, Any]) -> bool:
    computed = metadata.get("computed_from_manifest")
    if isinstance(computed, dict) and (computed.get("sha256") or computed.get("mtime")):
        return True
    if metadata.get("run_manifest_hash") or metadata.get("run_manifest_mtime"):
        return True
    return False


def _assess_metadata_trust(metadata: Dict[str, Any], selected_run_id: Optional[str]) -> tuple[bool, Optional[str], Optional[str]]:
    """Return (trusted, metadata_run_id, reason) for run metadata vs selected run."""
    # compat_mode enables legacy fallback; it does not imply run-level trust.
    if not isinstance(metadata, dict) or not metadata:
        return False, None, "metadata_missing"
    run_id = metadata.get("run_id")
    pipeline_version = metadata.get("pipeline_version")
    if not run_id or not pipeline_version or not _has_manifest_marker(metadata):
        return False, run_id if isinstance(run_id, str) else None, "metadata_legacy"
    if selected_run_id and run_id != selected_run_id:
        return False, run_id if isinstance(run_id, str) else None, "run_id_mismatch"
    return True, run_id if isinstance(run_id, str) else None, None


def _manifest_stale_reason(
    run_manifest: Dict[str, Any],
    selected_run_id: Optional[str],
) -> tuple[Optional[str], Optional[str]]:
    manifest_run_id = run_manifest.get("run_id")
    if selected_run_id and manifest_run_id and str(manifest_run_id) != str(selected_run_id):
        return "run_id_mismatch", f"manifest={manifest_run_id}, selected={selected_run_id}"

    components = run_manifest.get("inputs_fingerprint_components")
    if not isinstance(components, dict):
        return "missing_fingerprint_components", None

    contract_version = components.get("contract_version")
    if contract_version and contract_version != output_contract.CONTRACT_VERSION:
        return (
            "version_mismatch_contract",
            f"manifest={contract_version}, current={output_contract.CONTRACT_VERSION}",
        )

    normalization_version = components.get("normalization_version")
    if normalization_version and normalization_version != NORMALIZATION_VERSION:
        return (
            "version_mismatch_normalization",
            f"manifest={normalization_version}, current={NORMALIZATION_VERSION}",
        )

    return None, None


@dataclass(frozen=True)
class UIContext:
    book_name: str
    book_root: Path
    resolve: resolver.ResolveResult
    chosen_run_id: Optional[str]
    run_status: str
    banner_level: str
    banner_message: str
    artifacts_root: Path
    manifest_paths: Dict[str, Optional[Path]]
    manifest_health: str
    manifest_health_reason: Optional[str]
    progress_path: Optional[Path]
    log_path: Optional[Path]
    missing_required: List[str]
    present_required: List[str]
    required_artifacts: List[str]
    metadata: Dict[str, Any]
    run_manifest: Dict[str, Any]
    metadata_trusted: bool
    metadata_run_id: Optional[str]
    run_warnings: List[Dict[str, Any]]
    run_errors: List[Dict[str, Any]]
    is_locked: bool
    lock_run_id: Optional[str]
    lock_path: Path
    errors: List[str]
    warnings: List[str]


def load_ui_context(
    book_name: str,
    optional_run_id: Optional[str] = None,
    *,
    output_root: Optional[Path] = None,
    allow_incomplete_completed: bool = False,
) -> UIContext:
    safe_book_name = sanitize_book_name(book_name)
    output_root = Path(output_root or "output")
    book_root = resolver.book_dir(output_root, safe_book_name)

    explicit_run = bool(optional_run_id)
    if optional_run_id:
        resolved = resolver.resolve_explicit_run(book_root, str(optional_run_id))
    else:
        resolved = resolver.choose_run(book_root, prefer="default")

    selected_run_id = resolved.selected.run_id if resolved.selected else None
    warnings: List[str] = list(resolved.warnings or [])
    errors: List[str] = []
    run_dir = resolver.run_dir(book_root, selected_run_id) if selected_run_id else None
    if selected_run_id and run_dir and not run_dir.exists():
        if not explicit_run:
            retry = resolver.choose_run(book_root, prefer="default")
            retry_run_id = retry.selected.run_id if retry.selected else None
            retry_dir = resolver.run_dir(book_root, retry_run_id) if retry_run_id else None
            if retry_run_id and retry_dir and retry_dir.exists():
                warnings.append(
                    f"Selected run {selected_run_id} missing; re-resolved to {retry_run_id}."
                )
                resolved = retry
                selected_run_id = retry_run_id
                run_dir = retry_dir
            else:
                errors.append(f"Selected run {selected_run_id} is missing on disk.")
        else:
            errors.append(f"Explicit run {selected_run_id} is missing on disk.")

    artifacts_root = resolver.run_artifacts_dir(book_root, selected_run_id) if selected_run_id else book_root
    metadata = load_metadata(book_root, run_id=selected_run_id) if book_root.exists() else {}

    run_manifest_path = resolver.run_manifest_path(book_root, selected_run_id) if selected_run_id else None
    run_manifest = {}
    manifest_error = None
    if run_manifest_path:
        run_manifest, manifest_error = _read_json_with_error(run_manifest_path)
        if manifest_error and manifest_error != "missing":
            errors.append(f"Run manifest unreadable for {selected_run_id or '-'}: {manifest_error}")

    stage_manifest_path = resolver.run_stage_manifest_path(book_root, selected_run_id) if selected_run_id else None
    run_metadata_path = resolver.run_metadata_path(book_root, selected_run_id) if selected_run_id else None
    metadata_summary_path = resolver.metadata_summary_path(book_root)

    metadata_trusted, metadata_run_id, trust_reason = _assess_metadata_trust(metadata, selected_run_id)
    if not metadata_trusted:
        if trust_reason == "run_id_mismatch":
            warnings.append(
                "Selected run differs from metadata.run_id; metadata is stale/untrusted. "
                f"selected={selected_run_id or '-'} metadata={metadata_run_id or '-'} "
                "rerun or reselect the intended run."
            )
        elif trust_reason == "metadata_missing":
            warnings.append(
                f"Run metadata missing for {selected_run_id or '-'}; "
                "using manifest/contract for required/missing."
            )
        else:
            warnings.append(
                "Run metadata missing identifiers; treating metadata as legacy/untrusted. "
                "Rerun to refresh metadata or reselect the intended run."
            )

    manifest_meta = _manifest_meta(run_manifest_path)
    computed = metadata.get("computed_from_manifest") if isinstance(metadata, dict) else None
    if metadata_trusted and isinstance(computed, dict):
        if computed.get("sha256") and manifest_meta.get("sha256") and computed.get("sha256") != manifest_meta.get("sha256"):
            metadata_trusted = False
            warnings.append("Run metadata does not match current manifest hash; treating metadata as stale.")
        elif computed.get("mtime") and manifest_meta.get("mtime") and computed.get("mtime") != manifest_meta.get("mtime"):
            metadata_trusted = False
            warnings.append("Run metadata does not match current manifest mtime; treating metadata as stale.")

    manifest_health = "Missing"
    manifest_health_reason: Optional[str] = None
    manifest_stale_reason = None
    manifest_stale_detail = None
    if selected_run_id and run_manifest_path and run_manifest_path.exists():
        if manifest_error and manifest_error != "missing":
            manifest_health = "Corrupt"
            manifest_health_reason = (
                "unreadable_json"
                if str(manifest_error).startswith("invalid_json")
                else "unreadable_manifest"
            )
        elif not run_manifest:
            manifest_health = "Corrupt"
            manifest_health_reason = "invalid_manifest_content"
        else:
            manifest_stale_reason, manifest_stale_detail = _manifest_stale_reason(run_manifest, selected_run_id)
            if manifest_stale_reason:
                manifest_health = "Stale"
                manifest_health_reason = manifest_stale_reason
            else:
                manifest_health = "Healthy"
    else:
        if selected_run_id:
            manifest_health_reason = "missing_file"

    if manifest_health == "Stale" and manifest_stale_reason:
        detail = f"{manifest_stale_reason}: {manifest_stale_detail}" if manifest_stale_detail else manifest_stale_reason
        warnings.append(f"Run manifest may be stale: {detail}.")

    run_warnings = run_manifest.get("run_warnings") if isinstance(run_manifest.get("run_warnings"), list) else []
    if not run_warnings and (metadata_trusted or metadata.get("compat_mode")):
        run_warnings = metadata.get("run_warnings") if isinstance(metadata.get("run_warnings"), list) else []
    run_errors = run_manifest.get("run_errors") if isinstance(run_manifest.get("run_errors"), list) else []
    if not run_errors and (metadata_trusted or metadata.get("compat_mode")):
        run_errors = metadata.get("run_errors") if isinstance(metadata.get("run_errors"), list) else []

    run_status = str(
        run_manifest.get("status")
        or (metadata.get("status") if metadata_trusted else None)
        or "unknown"
    )
    banner_level, banner_message = resolver.format_resolve_banner(resolved)

    # Required/missing priority: run_manifest -> contract -> filesystem; metadata is display-only.
    if manifest_health in {"Missing", "Corrupt"}:
        required = list(output_contract.REQUIRED_ARTIFACTS.values())
        missing_required = []
        present_required = []
        warnings.append("Run manifest missing/unreadable; required/missing unavailable.")
    else:
        required = _required_from_manifest(run_manifest)
        if not required:
            required = list(output_contract.REQUIRED_ARTIFACTS.values())
        missing_required, present_required = _derive_required_presence(
            required=required,
            run_manifest=run_manifest,
            metadata=metadata if metadata_trusted else {},
            book_root=book_root,
            run_id=selected_run_id,
        )

    if selected_run_id and (not run_manifest_path or not run_manifest_path.exists()):
        errors.append(f"Run manifest missing for run {selected_run_id}.")

    if run_manifest.get("status") == "completed" and missing_required and not allow_incomplete_completed:
        errors.append(
            "Run manifest reports completed but required outputs are missing: "
            + ", ".join(missing_required)
        )

    progress_path = run_dir / "progress.json" if run_dir else None
    job_id = run_manifest.get("job_id")
    log_path = None
    if job_id:
        try:
            log_path = job_paths.log_path(output_root, safe_book_name, int(job_id))
        except Exception:
            log_path = None

    lock_path = book_root / ".lock"
    lock_payload = _safe_read_json(lock_path)
    lock_run_id = None
    if isinstance(lock_payload, dict):
        lock_run_id = lock_payload.get("run_id")

    manifest_paths = {
        "metadata_summary": metadata_summary_path,
        "run_metadata": run_metadata_path,
        "run_manifest": run_manifest_path,
        "stage_manifest": stage_manifest_path,
    }

    return UIContext(
        book_name=safe_book_name,
        book_root=book_root,
        resolve=resolved,
        chosen_run_id=selected_run_id,
        run_status=run_status,
        banner_level=banner_level,
        banner_message=banner_message,
        artifacts_root=artifacts_root,
        manifest_paths=manifest_paths,
        manifest_health=manifest_health,
        manifest_health_reason=manifest_health_reason,
        progress_path=progress_path,
        log_path=log_path,
        missing_required=missing_required,
        present_required=present_required,
        required_artifacts=required,
        metadata=metadata,
        run_manifest=run_manifest,
        metadata_trusted=metadata_trusted,
        metadata_run_id=metadata_run_id,
        run_warnings=run_warnings,
        run_errors=run_errors,
        is_locked=lock_path.exists(),
        lock_run_id=str(lock_run_id) if lock_run_id else None,
        lock_path=lock_path,
        errors=errors,
        warnings=warnings,
    )


def get_artifact_status(context: UIContext, name: str) -> Dict[str, Any]:
    """Resolve artifact path and status using run_manifest when available."""
    entry = None
    artifacts = context.run_manifest.get("artifacts") if isinstance(context.run_manifest, dict) else None
    if isinstance(artifacts, list):
        for item in artifacts:
            if not isinstance(item, dict):
                continue
            filename = item.get("filename") or item.get("name") or item.get("path")
            if filename == name or str(filename).endswith(str(name)):
                entry = item
                break

    path = resolver.resolve_artifact(context.book_root, name, run_id=context.chosen_run_id)
    exists = False
    missing_reason = None
    missing_detail = None
    if path:
        try:
            exists = path.exists()
        except PermissionError:
            exists = False
            missing_reason = MISSING_REASON_PERMISSION_DENIED
    required = name in context.required_artifacts
    if entry and "required" in entry:
        required = bool(entry.get("required"))

    if not exists and not missing_reason:
        if context.manifest_health == "Corrupt":
            missing_reason = MISSING_REASON_MANIFEST_CORRUPT
        elif context.manifest_health == "Missing":
            missing_reason = MISSING_REASON_MANIFEST_MISSING
        elif context.manifest_health == "Stale":
            missing_reason = MISSING_REASON_STALE_MANIFEST
        elif entry:
            missing_reason = MISSING_REASON_PLANNED_BUT_MISSING
            missing_detail = entry.get("missing_reason")
        elif required:
            missing_reason = MISSING_REASON_PLANNED_BUT_MISSING
        else:
            missing_reason = MISSING_REASON_NOT_PLANNED

    if not exists and not missing_reason:
        missing_reason = MISSING_REASON_UNKNOWN

    if missing_reason and missing_reason not in MISSING_REASON_CODES:
        missing_reason = MISSING_REASON_UNKNOWN
    return {
        "path": path,
        "exists": exists,
        "required": required,
        "missing_reason": missing_reason,
        "missing_detail": missing_detail,
    }
