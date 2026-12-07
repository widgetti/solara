import logging
import urllib.parse
from typing import Optional

from solara.routing import router_context
from solara.server import server, settings

logger = logging.getLogger("solara-enterprise.auth")


def _normalized_base_url() -> str:
    base_url = server.get_base_url()
    if base_url and not base_url.endswith("/"):
        base_url += "/"
    return base_url


def get_logout_url(return_to_path: Optional[str] = None):
    if return_to_path is None:
        router = router_context.get()
        return_to_path = router.path
    if return_to_path.startswith("/"):
        return_to_path = return_to_path[1:]
    base_url = _normalized_base_url()
    return_to_app = urllib.parse.quote(base_url + return_to_path)
    return_to = urllib.parse.quote(base_url + f"_solara/auth/logout?redirect_uri={return_to_app}")
    client_id = settings.oauth.client_id
    url = f"https://{settings.oauth.api_base_url}/{settings.oauth.logout_path}"
    if settings.oauth.logout_path.startswith("http"):
        url = settings.oauth.logout_path
    return f"{url}?returnTo={return_to}&redirect_uri={return_to}&post_logout_redirect_uri={return_to}&client_id={client_id}"


def get_login_url(return_to_path: Optional[str] = None):
    if return_to_path is None:
        router = router_context.get()
        return_to_path = router.path
    if return_to_path.startswith("/"):
        return_to_path = return_to_path[1:]
    base_url = _normalized_base_url()
    redirect_uri = urllib.parse.quote(base_url + return_to_path)
    root = server.get_root_path()
    return f"{root}/_solara/auth/login?redirect_uri={redirect_uri}"
