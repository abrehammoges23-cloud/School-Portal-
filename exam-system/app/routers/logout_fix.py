from fastapi import APIRouter, Request, status
from fastapi.responses import RedirectResponse

router = APIRouter(tags=["auth-logout"])


def _clear_session_and_redirect(request: Request):
    if hasattr(request, "session"):
        request.session.clear()
    response = RedirectResponse(url="/auth/login", status_code=status.HTTP_302_FOUND)
    for cookie_name in ("session", "access_token", "auth_token", "smartexam_session"):
        response.delete_cookie(key=cookie_name, path="/")
    return response


@router.get("/logout")
@router.post("/logout")
def logout_root(request: Request):
    return _clear_session_and_redirect(request)


@router.get("/auth/logout")
@router.post("/auth/logout")
def logout_auth(request: Request):
    return _clear_session_and_redirect(request)
