from starlette import status
from starlette.requests import Request

from alasio.backend.mpipe.token_backend import token_table
from alasio.ext.starapi.param import HTTPExceptionJson


async def require_electron(request: Request):
    """
    Electron-layer dependency: the request must carry a valid
    X-Alasio-Token (injected by the Electron main process webRequest;
    verified against the backend token table).

    This is the desktop client's whole credential: it holds no JWT (the
    login layer would only ever be needed for the cookie a third-party
    iframe cannot store). Remote browsers hold no such token at all, so
    this dependency alone refuses them.

    Args:
        request (Request):

    Raises:
        HTTPExceptionJson: 403 when the token is missing or invalid
    """
    if not token_table.verify_header(request):
        raise HTTPExceptionJson(
            status_code=status.HTTP_403_FORBIDDEN,
            err='AUTH_ELECTRON_ONLY',
        )
