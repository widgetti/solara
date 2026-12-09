from fastapi import FastAPI

from . import settings, starlette, vue_templates

# reuse the middleware stack of the starlette app (gzip, and the session
# middleware when auth is configured), so both entrypoints behave the same
app = FastAPI(routes=starlette.routes, middleware=starlette.middleware)

if settings.server.vue_templates_http:
    vue_templates.warn_if_unsupported()
