"""SBOM generation + security scanning endpoints."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select

from app.deps import get_session
from app.models import Pipeline, Project, Run, ScanReport, User, utcnow
from app.rbac import require_perm
from app.sbom import build_sbom
from app.scanner import (
    Finding,
    external_engines,
    findings_as_dicts,
    scan_pipeline_yaml,
    scan_workspace,
    summarize,
)

router = APIRouter(tags=["security"])


def _workspace_for(request: Request, project_id: int) -> Path:
    settings = request.app.state.settings
    return settings.storage_path / "projects" / str(project_id) / "workspace"


async def _do_scan(session, request: Request, project: Project,
                   run_id: int | None, workspace: Path) -> dict:
    sbom = build_sbom(workspace, project.name)
    findings: list[Finding] = scan_workspace(workspace)
    pipelines = (
        await session.execute(
            select(Pipeline).where(Pipeline.project_id == project.id)
        )
    ).scalars().all()
    for p in pipelines:
        findings.extend(scan_pipeline_yaml(p.yaml_def))
    engines = await external_engines(workspace)

    report = ScanReport(
        project_id=project.id, run_id=run_id, kind="sbom+scan",
        sbom_json=json.dumps(sbom),
        findings_json=json.dumps(findings_as_dicts(findings) + engines),
        created_at=utcnow(),
    )
    session.add(report)
    await session.commit()
    await session.refresh(report)
    return {
        "id": report.id,
        "project_id": report.project_id,
        "run_id": report.run_id,
        "kind": report.kind,
        "created_at": report.created_at.isoformat(),
        "component_count": len(sbom.get("components", [])),
        "finding_counts": summarize(findings),
        "engines": engines,
    }


@router.post("/projects/{project_id}/scan")
async def scan_project(
    project_id: int,
    request: Request,
    user: User = Depends(require_perm("scan:run")),
    session=Depends(get_session),
):
    project = await session.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")
    workspace = _workspace_for(request, project_id)
    workspace.mkdir(parents=True, exist_ok=True)
    return await _do_scan(session, request, project, None, workspace)


@router.post("/runs/{run_id}/scan")
async def scan_run(
    run_id: int,
    request: Request,
    user: User = Depends(require_perm("scan:run")),
    session=Depends(get_session),
):
    run = await session.get(Run, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    pipeline = await session.get(Pipeline, run.pipeline_id)
    project = await session.get(Project, pipeline.project_id) if pipeline else None
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")
    settings = request.app.state.settings
    workspace = settings.storage_path / "runs" / str(run_id)
    if not workspace.exists():
        raise HTTPException(status_code=404,
                            detail="run workspace not retained (run may have been cleaned up)")
    return await _do_scan(session, request, project, run_id, workspace)


@router.get("/projects/{project_id}/scans")
async def list_scans(
    project_id: int,
    _user: User = Depends(require_perm("scan:run")),
    session=Depends(get_session),
):
    rows = (
        await session.execute(
            select(ScanReport)
            .where(ScanReport.project_id == project_id)
            .order_by(ScanReport.id.desc())
            .limit(50)
        )
    ).scalars().all()
    return [
        {
            "id": r.id, "run_id": r.run_id, "kind": r.kind,
            "created_at": r.created_at.isoformat(),
            "component_count": len(json.loads(r.sbom_json).get("components", [])),
        }
        for r in rows
    ]


@router.get("/scans/{scan_id}")
async def get_scan(
    scan_id: int,
    _user: User = Depends(require_perm("scan:run")),
    session=Depends(get_session),
):
    report = await session.get(ScanReport, scan_id)
    if report is None:
        raise HTTPException(status_code=404, detail="scan report not found")
    return {
        "id": report.id,
        "project_id": report.project_id,
        "run_id": report.run_id,
        "kind": report.kind,
        "created_at": report.created_at.isoformat(),
        "sbom": json.loads(report.sbom_json),
        "findings": json.loads(report.findings_json),
    }