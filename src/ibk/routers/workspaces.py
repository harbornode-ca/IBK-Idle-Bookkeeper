from __future__ import annotations

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from ibk.deps import require_csrf, require_workspace_user
from ibk.services import auth as auth_service
from ibk.templating import templates

router = APIRouter(
    prefix="/workspaces",
    dependencies=[Depends(require_workspace_user), Depends(require_csrf)],
)


@router.get("/picker", response_class=HTMLResponse)
def workspace_picker(request: Request):
    return templates.TemplateResponse(
        request,
        "_workspace_picker.html",
        {
            "workspaces": request.state.workspaces,
            "active_workspace_id": request.state.active_workspace_id,
        },
    )


@router.post("/select")
def select_workspace(request: Request, workspace_id: str = Form("")):
    response = RedirectResponse("/", status_code=303)
    if workspace_id in ("", "all"):
        response.delete_cookie("ibk_workspace", path="/")
        return response

    valid_ids = {row["id"] for row in request.state.workspaces}
    try:
        selected_id = int(workspace_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Workspace not found.") from exc
    if selected_id not in valid_ids:
        raise HTTPException(status_code=404, detail="Workspace not found.")

    response.set_cookie(
        "ibk_workspace",
        str(selected_id),
        httponly=True,
        secure=request.app.state.config.secure_cookies,
        samesite="lax",
        path="/",
        max_age=auth_service.SESSION_HOURS * 60 * 60,
    )
    return response
