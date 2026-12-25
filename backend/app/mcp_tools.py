"""MCP tools exposed to the Hermes agent (mounted at ``/mcp`` inside Backend).

Two data capabilities, no user context, mapped to the three-database
architecture:
- ФИС ГИА (synthetic EGE results source, ``mai_fis_gia`` DB) — read-only:
  ``search_synthetic_ege_results`` (full name + date of birth),
  ``list_synthetic_ege_candidates`` and ``get_synthetic_ege_results``
  (browse the registry by candidate id);
- admission data — fixed read-only queries through read_admissions.

The Backend service database (agent_sessions, telegram_checkpoints) is NOT
reachable from any tool below.

None of the tools is bound to a user profile: there are no user accounts in
the system, and the trusted-context header is not sent to the MCP server.
"""

from contextlib import contextmanager
from datetime import date

from fastapi.encoders import jsonable_encoder
from fastmcp import FastMCP
from sqlalchemy import column, func, select, table, text

from app.db import FisSessionLocal, OwnSessionLocal
from app.models import SyntheticEgeCandidate, SyntheticEgeResult

mcp = FastMCP("MAI-Agent tools")


# ─────────────────────────────────────────────────────────────────────────────
# Synthetic ФИС ГИА registry (test EGE data source) — mai_fis_gia database
@contextmanager
def _read_only(factory):
    """One read-only transaction per MCP call. Never commit a tool session."""
    with factory() as db:
        dialect = db.get_bind().dialect.name
        if dialect == "postgresql":
            db.execute(text("SET TRANSACTION READ ONLY"))
        elif dialect == "sqlite":
            db.execute(text("PRAGMA query_only = ON"))
        else:
            raise RuntimeError("Unsupported MCP database")
        try:
            yield db
        finally:
            if dialect == "sqlite":
                db.execute(text("PRAGMA query_only = OFF"))
            db.rollback()


def normalize_full_name(value: str) -> str:
    return " ".join(value.split()).casefold()


def alternate_full_name_order(value: str) -> str | None:
    parts = value.split()
    if len(parts) != 3:
        return None
    return " ".join((*parts[1:], parts[0]))


def search_synthetic_candidates(db, full_name: str, date_of_birth: date) -> dict[str, object]:
    """Look the person up in the synthetic registry by full name + date of birth.

    Names are compared ignoring case and extra whitespace, with an exact date
    of birth; both surname-first and given-name-first orderings are accepted
    for three-part names. All matching rows are reported (ambiguous match).
    """
    needle = normalize_full_name(full_name)
    if not needle:
        raise ValueError("Full name is required")
    alternate = alternate_full_name_order(needle)
    candidates = db.scalars(
        select(SyntheticEgeCandidate).where(
            SyntheticEgeCandidate.date_of_birth == date_of_birth
        )
    )
    matched = []
    for candidate in candidates:
        name = normalize_full_name(candidate.full_name)
        if name in (needle, alternate) or alternate_full_name_order(name) == needle:
            matched.append(candidate)
    matches = []
    for item in sorted(matched, key=lambda candidate: candidate.candidate_id):
        results = db.scalars(
            select(SyntheticEgeResult)
            .where(
                SyntheticEgeResult.candidate_id == item.candidate_id,
                SyntheticEgeResult.status == "valid",
            )
            .order_by(SyntheticEgeResult.subject, SyntheticEgeResult.year.desc())
        )
        matches.append(
            {
                "candidate_id": item.candidate_id,
                "full_name": item.full_name,
                "date_of_birth": item.date_of_birth,
                "results": [
                    {"subject": row.subject, "year": row.year, "score": row.score}
                    for row in results
                ],
            }
        )
    return {
        "match_count": len(matches),
        "ambiguous": len(matches) > 1,
        "matches": matches,
    }


@mcp.tool
def search_synthetic_ege_results(full_name: str, date_of_birth: date) -> dict[str, object]:
    """Search the synthetic test EGE registry (imitation of ФИС ГИА) by full name and date of birth.

    Use it when the person gives their full name (surname, first name,
    patronymic) and date of birth (YYYY-MM-DD).

    Returns match_count and the matches (subject, year, score per result):
    - match_count == 1: present the found results to the user.
    - match_count == 0: tell the user that no record was found and suggest
      checking the full name and date of birth. Do not guess a person.
    - match_count > 1 (ambiguous): tell the user that several records share
      the same full name and date of birth. Do not offer a choice between
      records automatically.
    """
    with _read_only(FisSessionLocal) as db:
        return jsonable_encoder(search_synthetic_candidates(db, full_name, date_of_birth))


@mcp.tool
def list_synthetic_ege_candidates(limit: int = 100, offset: int = 0) -> dict[str, object]:
    """List people from the synthetic ФИС ГИА registry (ordered by candidate_id).

    Use it to look up synthetic candidates by ID.

    Args:
        limit: maximum number of candidates per page (default 100, max 500).
        offset: zero-based offset of the first candidate of the page.
    """
    rows_limit = max(1, min(int(limit or 100), 500))
    with _read_only(FisSessionLocal) as db:
        total_count = db.scalar(select(func.count(SyntheticEgeCandidate.candidate_id)))
        rows = db.scalars(
            select(SyntheticEgeCandidate)
            .order_by(SyntheticEgeCandidate.candidate_id)
            .limit(rows_limit)
            .offset(max(0, int(offset or 0)))
        )
        return jsonable_encoder(
            {
                "total": int(total_count or 0),
                "limit": rows_limit,
                "offset": max(0, int(offset or 0)),
                "candidates": [
                    {
                        "candidate_id": c.candidate_id,
                        "full_name": c.full_name,
                        "date_of_birth": c.date_of_birth,
                    }
                    for c in rows
                ],
            }
        )


@mcp.tool
def get_synthetic_ege_results(candidate_id: str) -> dict[str, object]:
    """Get all valid ЕGE results of one synthetic ФИС ГИА candidate by id.

    Use it together with list_synthetic_ege_candidates to read a person's
    results (candidate_id looks like SYN-1001).

    Args:
        candidate_id: the registry id of the person.
    """
    candidate_id = (candidate_id or "").strip()
    if not candidate_id:
        raise ValueError("candidate_id is required")
    with _read_only(FisSessionLocal) as db:
        candidate = db.get(SyntheticEgeCandidate, candidate_id)
        if candidate is None:
            raise ValueError(f"Candidate {candidate_id} not found in the synthetic registry")
        results = db.scalars(
            select(SyntheticEgeResult)
            .where(
                SyntheticEgeResult.candidate_id == candidate_id,
                SyntheticEgeResult.status == "valid",
            )
            .order_by(SyntheticEgeResult.subject, SyntheticEgeResult.year.desc())
        )
        return jsonable_encoder(
            {
                "candidate_id": candidate.candidate_id,
                "full_name": candidate.full_name,
                "date_of_birth": candidate.date_of_birth,
                "results": [
                    {"subject": r.subject, "year": r.year, "score": r.score}
                    for r in results
                ],
            }
        )


# ─────────────────────────────────────────────────────────────────────────────
# Only these tables and columns can appear in generated SELECT statements.
_FIELDS = {
    "applicants": "id full_name date_of_birth contact",
    "ege_scores": "id applicant_id candidate_id subject year score",
    "applications": "id applicant_id program_code program_name form status",
    "ratings": "id program_code form year applicant_id place total_score",
    "knowledge_sources": "id title url",
    "knowledge_chunks": "id source_id ordinal content",
}
_TABLES = {
    name: table(name, *(column(field) for field in fields.split()))
    for name, fields in _FIELDS.items()
}


@mcp.tool
def read_admissions(
    dataset: str, filters: dict[str, str] | None = None, limit: int = 100, offset: int = 0
) -> dict[str, object]:
    """Read applicants, ege_scores, applications, ratings, knowledge_sources or knowledge_chunks.

    Use exact column/value filters, e.g. {"program_code": "01.03.02"}.
    No SQL input. Results are ordered by id and limited to 500 rows.
    """
    source = _TABLES.get(dataset)
    if source is None:
        raise ValueError("Unknown dataset")
    statement = select(source)
    for field, value in (filters or {}).items():
        if field not in source.c:
            raise ValueError("Unknown filter column")
        statement = statement.where(source.c[field] == value)
    size = max(1, min(limit, 500))
    statement = statement.order_by(source.c.id).limit(size).offset(max(0, offset))
    with _read_only(OwnSessionLocal) as db:
        rows = [dict(row) for row in db.execute(statement).mappings()]
        return {"columns": list(source.c.keys()), "rows": jsonable_encoder(rows),
                "row_count": len(rows), "limit": size}
