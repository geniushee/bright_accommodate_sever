"""
Manual batch orchestrator for NASA Black Marble VNP46A3 (Monthly Nighttime Lights):
  Phase 1 (discover_vnp46a3_granules):
    Queries NASA LAADS DAAC API v2 (/api/v2/content/details) for VNP46A3 HDF5
    granules within the requested region bounds (default: East Asia, lat 20..50,
    lon 100..150) and temporal range.
  Phase 2 (download_vnp46a3_granules):
    Streams each HDF5 file into container-local temporary storage using Bearer
    token auth, uploads it to the raw object storage bucket
    (starlight-raw/{raw_prefix}/{year}/{filename}), and writes a batch manifest
    JSON summarizing downloaded/skipped/failed granules.
"""

from __future__ import annotations

import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

try:
    from settings import get_staging_dir, get_vnp46a3_raw_prefix
    from storage import StorageBackend, get_storage_backend
except ImportError:
    _packages_dir = str(Path(__file__).resolve().parent.parent)
    if _packages_dir not in sys.path:
        sys.path.insert(0, _packages_dir)
    from settings import get_staging_dir, get_vnp46a3_raw_prefix
    from storage import StorageBackend, get_storage_backend

from .client import (
    download_vnp46a3_file,
    parse_vnp46_filename,
    search_vnp46a3_files,
)


def _granule_raw_key(raw_prefix: str, granule: dict[str, Any]) -> str:
    prefix = raw_prefix.strip("/")
    name = str(granule["name"]).strip()
    year = granule.get("year")
    if year is None:
        parsed = parse_vnp46_filename(name)
        year = parsed["year"] if parsed else "unknown"
    return f"{prefix}/{year}/{name}"


def _manifest_raw_key(raw_prefix: str, discovery: dict[str, Any]) -> str:
    prefix = raw_prefix.strip("/")
    temporal_slug = re.sub(r"[^0-9A-Za-z._-]+", "_", str(discovery.get("temporalRange") or "latest"))
    region = discovery.get("region")
    if region:
        region_slug = re.sub(r"[^0-9A-Za-z_-]+", "_", str(region))
    else:
        b = discovery.get("bounds", {})
        region_slug = (
            f"lat{int(b.get('south', 0))}_{int(b.get('north', 0))}_"
            f"lon{int(b.get('west', 0))}_{int(b.get('east', 0))}"
        )
    return f"{prefix}/manifests/{region_slug}_{temporal_slug}_manifest.json"


def discover_vnp46a3_granules(
    *,
    year: int | None = None,
    month: int | None = None,
    temporal_range: str | None = None,
    region: str | None = None,
    lat_min: int | float | None = None,
    lat_max: int | float | None = None,
    lon_min: int | float | None = None,
    lon_max: int | float | None = None,
    product: str | None = None,
    archive_set: str | None = None,
    base_url: str | None = None,
    token: str | None = None,
    strict_tile_filter: bool = True,
    timeout: int = 60,
    json_fetcher: Callable[[str, dict[str, str], int], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Phase 1: Discover VNP46A3 HDF5 granules from NASA LAADS DAAC API v2."""
    return search_vnp46a3_files(
        year=year,
        month=month,
        temporal_range=temporal_range,
        region=region,
        lat_min=lat_min,
        lat_max=lat_max,
        lon_min=lon_min,
        lon_max=lon_max,
        product=product,
        archive_set=archive_set,
        base_url=base_url,
        token=token,
        strict_tile_filter=strict_tile_filter,
        timeout=timeout,
        json_fetcher=json_fetcher,
    )


def download_vnp46a3_granules(
    discovery: dict[str, Any],
    *,
    raw_prefix: str | None = None,
    token: str | None = None,
    overwrite: bool = False,
    dry_run: bool = False,
    verify_hdf5_signature: bool = True,
    timeout: int = 300,
    staging_dir: str | Path | None = None,
    backend: StorageBackend | None = None,
    downloader: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """
    Phase 2: Stream-download discovered VNP46A3 HDF5 granules and upload them
    to the raw storage scope, then write a summary manifest JSON.
    """
    store = backend or get_storage_backend()
    prefix = (raw_prefix if raw_prefix is not None else get_vnp46a3_raw_prefix()).strip("/")
    granules = list(discovery.get("granules") or [])
    dl_fn = downloader or download_vnp46a3_file

    staging_root = Path(staging_dir or get_staging_dir())
    staging_root.mkdir(parents=True, exist_ok=True)

    downloaded_count = 0
    skipped_count = 0
    planned_count = 0
    total_bytes = 0
    items: list[dict[str, Any]] = []

    with tempfile.TemporaryDirectory(prefix="vnp46a3_", dir=str(staging_root)) as tmp_dir:
        tmp_root = Path(tmp_dir)

        for idx, granule in enumerate(granules, start=1):
            name = str(granule["name"])
            raw_key = _granule_raw_key(prefix, granule)
            already_exists = store.exists("raw", raw_key)

            if already_exists and not overwrite:
                print(
                    f"[VNP46A3] ({idx}/{len(granules)}) skip existing raw/{raw_key}",
                    file=sys.stderr,
                    flush=True,
                )
                skipped_count += 1
                items.append(
                    {
                        **granule,
                        "rawKey": raw_key,
                        "status": "skipped_existing",
                    }
                )
                continue

            if dry_run:
                planned_count += 1
                items.append(
                    {
                        **granule,
                        "rawKey": raw_key,
                        "status": "dry_run",
                    }
                )
                continue

            tmp_file = tmp_root / name
            try:
                print(
                    f"[VNP46A3] ({idx}/{len(granules)}) downloading {name}...",
                    file=sys.stderr,
                    flush=True,
                )
                dl_info = dl_fn(
                    granule["downloadsLink"],
                    tmp_file,
                    token=token,
                    timeout=timeout,
                    verify_hdf5_signature=verify_hdf5_signature,
                    expected_size=granule.get("sizeBytes"),
                    expected_checksum=granule.get("checksum"),
                )
                raw_uri = store.upload_file(
                    scope="raw",
                    key=raw_key,
                    src_path=tmp_file,
                    content_type="application/x-hdf5",
                )
                file_bytes = int(dl_info.get("sizeBytes") or tmp_file.stat().st_size)
                total_bytes += file_bytes
                downloaded_count += 1
                print(
                    f"[VNP46A3] ({idx}/{len(granules)}) uploaded raw/{raw_key} ({file_bytes / 1024 / 1024:.1f} MB)",
                    file=sys.stderr,
                    flush=True,
                )
                items.append(
                    {
                        **granule,
                        "rawKey": raw_key,
                        "rawUri": raw_uri,
                        "downloadedBytes": file_bytes,
                        "status": "downloaded",
                    }
                )
            finally:
                if tmp_file.exists():
                    try:
                        tmp_file.unlink()
                    except OSError:
                        pass

    manifest_key = _manifest_raw_key(prefix, discovery)
    manifest_payload: dict[str, Any] = {
        "product": discovery.get("product", "VNP46A3"),
        "archiveSet": discovery.get("archiveSet"),
        "temporalRange": discovery.get("temporalRange"),
        "region": discovery.get("region"),
        "bounds": discovery.get("bounds"),
        "targetTiles": discovery.get("targetTiles", []),
        "queryUrl": discovery.get("queryUrl"),
        "backend": store.backend_name,
        "rawPrefix": prefix,
        "dryRun": dry_run,
        "overwrite": overwrite,
        "updatedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "summary": {
            "discovered": len(granules),
            "downloaded": downloaded_count,
            "skippedExisting": skipped_count,
            "plannedDryRun": planned_count,
            "downloadedBytes": total_bytes,
        },
        "files": items,
    }

    manifest_uri: str | None = None
    if not dry_run:
        manifest_uri = store.put_json(
            scope="raw",
            key=manifest_key,
            payload=manifest_payload,
            cache_control=None,
        )

    return {
        "backend": store.backend_name,
        "rawPrefix": prefix,
        "dryRun": dry_run,
        "discovered": len(granules),
        "downloaded": downloaded_count,
        "skippedExisting": skipped_count,
        "plannedDryRun": planned_count,
        "downloadedBytes": total_bytes,
        "manifestKey": manifest_key,
        "manifestUri": manifest_uri,
        "files": items,
    }


def run_vnp46a3_batch(
    *,
    year: int | None = None,
    month: int | None = None,
    temporal_range: str | None = None,
    region: str | None = None,
    lat_min: int | float | None = None,
    lat_max: int | float | None = None,
    lon_min: int | float | None = None,
    lon_max: int | float | None = None,
    product: str | None = None,
    archive_set: str | None = None,
    base_url: str | None = None,
    raw_prefix: str | None = None,
    public_prefix: str = "nasa/vnp46a3",
    render_tiles: bool = False,
    publish_latest: bool = True,
    token: str | None = None,
    overwrite: bool = False,
    dry_run: bool = False,
    strict_tile_filter: bool = True,
    verify_hdf5_signature: bool = True,
    timeout: int = 300,
    staging_dir: str | Path | None = None,
    backend: StorageBackend | None = None,
    json_fetcher: Callable[[str, dict[str, str], int], dict[str, Any]] | None = None,
    downloader: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """
    End-to-end manual batch: discover VNP46A3 HDF5 granules via NASA LAADS API v2
    -> stream download with Bearer token -> upload to raw object storage + manifest
    -> optionally render 10°x10° Web Mercator RGBA VIIRS tiles to public storage.
    """
    discovery = discover_vnp46a3_granules(
        year=year,
        month=month,
        temporal_range=temporal_range,
        region=region,
        lat_min=lat_min,
        lat_max=lat_max,
        lon_min=lon_min,
        lon_max=lon_max,
        product=product,
        archive_set=archive_set,
        base_url=base_url,
        token=token,
        strict_tile_filter=strict_tile_filter,
        json_fetcher=json_fetcher,
    )

    ingest = download_vnp46a3_granules(
        discovery,
        raw_prefix=raw_prefix,
        token=token,
        overwrite=overwrite,
        dry_run=dry_run,
        verify_hdf5_signature=verify_hdf5_signature,
        timeout=timeout,
        staging_dir=staging_dir,
        backend=backend,
        downloader=downloader,
    )

    tiles_result: dict[str, Any] | None = None
    if render_tiles and not dry_run:
        from .processor import render_vnp46a3_tiles

        tiles_result = render_vnp46a3_tiles(
            ingest,
            discovery,
            public_prefix=public_prefix,
            publish_latest=publish_latest,
            staging_dir=staging_dir,
            backend=backend,
        )

    result: dict[str, Any] = {
        "discovery": {
            "product": discovery["product"],
            "archiveSet": discovery["archiveSet"],
            "temporalRange": discovery["temporalRange"],
            "region": discovery["region"],
            "bounds": discovery["bounds"],
            "targetTiles": discovery["targetTiles"],
            "queryUrl": discovery["queryUrl"],
            "totalGranules": discovery["totalGranules"],
        },
        "ingest": ingest,
    }
    if tiles_result is not None:
        result["tiles"] = tiles_result
    return result
