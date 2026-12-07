import logging
from pathlib import Path

import tornado.web
from jupyter_server.base.handlers import JupyterHandler

from solara.server import settings
from solara.server.cdn_helper import get_content_type, get_data, get_security_headers

logger = logging.getLogger("Solara.cdn")


class CdnHandler(JupyterHandler):
    def initialize(self, cache_directory=None):
        self.cache_directory = cache_directory
        logging.info("Using %r as cache directory", self.cache_directory or settings.assets.proxy_cache_dir)

    def set_default_headers(self):
        super().set_default_headers()
        for name, value in get_security_headers().items():
            self.set_header(name, value)

    def write_error(self, status_code: int, **kwargs):
        self.set_header("Content-Type", "text/plain; charset=utf-8")
        for name, value in get_security_headers().items():
            self.set_header(name, value)
        self.finish(f"HTTP {status_code}: {self._reason}")

    async def get(self, path=None):
        if not path:
            raise tornado.web.HTTPError(404)
        cache_directory = Path(self.cache_directory) if self.cache_directory is not None else settings.assets.proxy_cache_dir
        try:
            content = get_data(cache_directory, path)
        except Exception as e:
            logger.warning(e)
            raise tornado.web.HTTPError(404)

        content_type = get_content_type(path)
        self.set_header("Content-Type", content_type)
        for name, value in get_security_headers(content_type).items():
            self.set_header(name, value)
        self.write(content)
