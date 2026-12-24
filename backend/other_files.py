"""The files of a repository that aren't indexed: images, fonts, PDFs, plain text.

Heroku wipes the disk on every restart. `Repository.files` restores the code; this keeps the rest, as one ZIP per
repository, so a restored repository (and its download) is complete. Dependencies and .env files are left out, exactly as
in a download.
"""
import io
import json
import os
import zipfile
from typing import Iterable, List, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from backend.db_models import RepositoryOtherFiles
from backend.repo_zip import downloadable_files

MAX_OTHER_FILES_BYTES = int(os.getenv("MAX_OTHER_FILES_MB", "20")) * 1024 * 1024   # per repository, before compression


def pack_other_files(root: str, saved_paths: Iterable[str]) -> Tuple[Optional[bytes], List[str]]:
    """(a ZIP of the files under `root` that aren't in `saved_paths`, the ones that didn't fit). Small files go first."""
    saved = {path.replace("\\", "/") for path in saved_paths}
    others = sorted((os.path.getsize(full), rel, full) for full, rel in downloadable_files(root) if rel not in saved)
    packed, left_out, total = io.BytesIO(), [], 0
    with zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED) as zf:
        for size, rel, full in others:
            if total + size > MAX_OTHER_FILES_BYTES:
                left_out.append(rel)
                continue
            total += size
            zf.write(full, rel)
    return (packed.getvalue() if len(left_out) < len(others) else None), sorted(left_out)


async def save_other_files(db, repository_id: str, archive: Optional[bytes], left_out: List[str]) -> None:
    """Add to the current transaction; the caller commits."""
    row = insert(RepositoryOtherFiles).values(repository_id=repository_id, archive=archive, left_out=json.dumps(left_out))
    await db.execute(row.on_conflict_do_update(
        index_elements=[RepositoryOtherFiles.repository_id],
        set_={"archive": row.excluded.archive, "left_out": row.excluded.left_out},
    ))


async def load_other_files(db, repository_id: str) -> Optional[bytes]:
    return (await db.execute(select(RepositoryOtherFiles.archive).where(
        RepositoryOtherFiles.repository_id == repository_id))).scalar_one_or_none()


async def files_left_out(db, repository_id: str) -> List[str]:
    left_out = (await db.execute(select(RepositoryOtherFiles.left_out).where(
        RepositoryOtherFiles.repository_id == repository_id))).scalar_one_or_none()
    return json.loads(left_out) if left_out else []
