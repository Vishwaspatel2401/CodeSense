from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query

from app.store import job_store

router = APIRouter(tags=["jobs"])


@router.get("/jobs")
async def list_jobs(
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
) -> dict:
    rows = job_store.list_all()
    page = rows[skip : skip + limit]
    return {
        "total": len(rows),
        "skip": skip,
        "limit": limit,
        "jobs": [r.to_summary_dict() for r in page],
    }


@router.get("/jobs/{request_id}")
async def get_job(request_id: str) -> dict:
    rec = job_store.get(request_id)
    if not rec:
        raise HTTPException(status_code=404, detail="Job not found")
    body = rec.to_summary_dict()
    body["error_message"] = rec.error_message
    if rec.state is not None:
        body["workflow_state"] = rec.state.model_dump(mode="json")
    return body


@router.get("/jobs/{request_id}/events")
async def get_job_events(request_id: str) -> dict:
    rec = job_store.get(request_id)
    if not rec:
        raise HTTPException(status_code=404, detail="Job not found")
    return {
        "request_id": request_id,
        "events": [e.to_json_dict() for e in rec.events],
    }


@router.get("/repos")
async def list_repos() -> dict:
    return {"repos": job_store.repos_with_jobs()}


@router.get("/repos/{owner}/{repo}/prs")
async def list_repo_prs(owner: str, repo: str) -> dict:
    full = f"{owner}/{repo}"
    jobs = job_store.list_by_repo(full)
    prs: dict[int, int] = {}
    for j in jobs:
        prs[j.pr_number] = prs.get(j.pr_number, 0) + 1
    return {
        "repo_full_name": full,
        "pr_numbers": sorted(prs.keys(), reverse=True),
        "run_counts": {str(k): v for k, v in sorted(prs.items(), reverse=True)},
    }


@router.get("/repos/{owner}/{repo}/prs/{pr_number}")
async def list_repo_pr_jobs(owner: str, repo: str, pr_number: int) -> dict:
    full = f"{owner}/{repo}"
    jobs = [j for j in job_store.list_by_repo(full) if j.pr_number == pr_number]
    return {
        "repo_full_name": full,
        "pr_number": pr_number,
        "jobs": [r.to_summary_dict() for r in jobs],
    }
