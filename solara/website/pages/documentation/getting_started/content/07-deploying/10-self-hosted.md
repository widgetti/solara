---
title: Deploying and hosting your own Solara app
description: Solara is compatible with many different hosting solutions, such as Flask, Starlette, FastAPI, and Voila.
---
# Self hosted deployment

 * [Flask](#flask)
 * [Starlette](#starlette)
 * [FastAPI](#fastapi)
 * [Voila](#voila)
 * [Panel](#panel)
 * [Nginx](#nginx)
 * [Allowed origins](#allowed-origins)
 * [Docker](#docker)


Solara runs on several web frameworks, such as

 * [Flask](https://flask.palletsprojects.com/)
 * [Starlette](https://www.starlette.io/) (and thus [FastAPI](https://fastapi.tiangolo.com/))

The most straightforward and well-tested method to deploy Solara is through the `solara run` command:

    $ solara run sol.py --production

which uses Starlette under the hood.

Your `sol.py` file could resemble the following:

```python
import solara

clicks = solara.reactive(0)


@solara.component
def Page():
    color = "green"
    if clicks.value >= 5:
        color = "red"

    def increment():
        clicks.value += 1
        print("clicks", clicks)  # noqa

    solara.Button(label=f"Clicked: {clicks}", on_click=increment, color=color)
```


If you're aiming to integrate Solara with other web frameworks such as [Flask](https://flask.palletsprojects.com/deploying/), [Starlette](https://www.starlette.io/), or [FastAPI](https://fastapi.tiangolo.com/), you normally do not execute `solara run sol.py`.
Instead, start your chosen web framework as directed by their documentation and configure Solara via environment variables. For instance, instead of running the development server like `solara run sol.py`, set the `SOLARA_APP` environment variable to `sol.py`:

    $ export SOLARA_APP=sol.py
    # run flask or starlette

or look at the examples below for more detailed instructions per web framework. Note that when solara is used this way it [by default runs in production mode](https://solara.dev/documentation/advanced/understanding/solara-server).

## Flask

For Flask, you can consult [the Flask documentation](https://flask.palletsprojects.com/deploying/).

A common solution is to use [gunicorn](https://gunicorn.org/) as the WSGI HTTP Server.

A typical command would be:
```
$ SOLARA_APP=sol.py gunicorn --workers 4 --threads=20 -b 0.0.0.0:8765 solara.server.flask:app
```

Note that we need at least 1 thread per user due to the use of a websocket. *Make sure you understand the implications of using multiple workers by reading [about handling multiple workers with solara server](https://solara.dev/documentation/advanced/understanding/solara-server#handling-multiple-workers)*

### Embedding in an existing Flask application

If you already have a Flask app and want to add your Solara app behind a prefix, say `'/solara/'`, you can add the [Blueprint](https://flask.palletsprojects.com/blueprints/) to your existing app as follows.

```python
from flask import Flask
import solara.server.flask

app = Flask(__name__)
app.register_blueprint(solara.server.flask.blueprint, url_prefix="/solara/")

@app.route("/")
def hello_world():
    return "<p>Hello, World!</p>"
```

Save this file as `"app.py"` and run

    $  SOLARA_APP=sol.py flask run
     * Running on http://127.0.0.1:5000/

If you navigate to [http://127.0.0.1:5000/solara](http://127.0.0.1:5000/solara) you should see the Solara app.

## Starlette

For [Starlette](https://www.starlette.io/) we will assume [uvicorn](http://www.uvicorn.org/) for the ASGI webserver and follow their [deployment documentation](https://www.uvicorn.org/deployment/):

```
$ SOLARA_APP=sol.py uvicorn --workers 4 --host 0.0.0.0 --port 8765 solara.server.starlette:app
```

*Make sure you understand the implications of using multiple workers by reading [about handling multiple workers with solara server](https://solara.dev/documentation/advanced/understanding/solara-server#handling-multiple-workers)*

### Embedding in an existing Starlette application

If you already have a Starlette app and want to add your Solara app behind a prefix, say `'/solara/'`, you can mount the Starlette routes for Solara to your existing app as follows.

```python
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route

import solara.server.starlette


def myroot(request: Request):
    return JSONResponse({"framework": "solara"})


routes = [
    Route("/", endpoint=myroot),
    Mount("/solara/", routes=solara.server.starlette.routes),
]

app = Starlette(routes=routes)
```

Save this file as `"solara_on_starlette.py"` and run

```
$  SOLARA_APP=sol.py uvicorn solara_on_starlette:app
...
INFO:     Uvicorn running on http://127.0.0.1:8000 (Press CTRL+C to quit)
...
```

If you navigate to [http://127.0.0.1:8000/solara](http://127.0.0.1:8000/solara) you should see the Solara app.

## FastAPI

Since [FastAPI](https://fastapi.tiangolo.com/) is built on Starlette, see the section on [Starlette](#starlette) about how to deploy a Starlette app.

### Embedding in an existing FastAPI application

Use `app.mount` to mount the Solara app into your existing FastAPI app.

```python
from fastapi import FastAPI
import solara.server.fastapi

app = FastAPI()


@app.get("/")
def read_root():
    return {"Hello": "World"}


app.mount("/solara/", app=solara.server.fastapi.app)
```

Save this file as `"solara_on_fastapi.py"` and run

```
$  SOLARA_APP=sol.py uvicorn solara_on_fastapi:app
...
INFO:     Uvicorn running on http://127.0.0.1:8000 (Press CTRL+C to quit)
...
```

If you navigate to [http://127.0.0.1:8000/solara](http://127.0.0.1:8000/solara) you should see the Solara app.


## Voila

If you use Voila, [you can use those deployment options](https://voila.readthedocs.io/en/stable/deploy.html).

Make sure you run a notebook where you display the app, e.g.
```python
@solara.component
def Page():
    ...
element = Page()
display(element)
```

Or consider using [Voila-vuetify](https://github.com/voila-dashboards/voila-vuetify).

Solara apps in Voila do not have support for [routing](/documentation/advanced/understanding/routing)/[multipage](/documentation/advanced/howto/multipage).


## Panel

[Panel](https://panel.holoviz.org/) supports [IPyWidgets](https://panel.holoviz.org/reference/panes/IPyWidget.html), which
means we can also embed the resulting widget from Reacton or Solara. See their [section on deployment](https://panel.holoviz.org/user_guide/Server_Deployment.html) and use the following code as an example of how to include a react component.
```python
import panel as pn
import solara


@solara.component
def ButtonClick(label="Hi"):
    clicks, set_clicks = solara.use_state(0)
    def increment():
        set_clicks(clicks + 1)
    return solara.Button(f"{label}: Clicked {clicks} times", on_click=increment)

# this creates just an element, Panel doesn't know what to do with that
element = ButtonClick("Solara+Panel")
# we explicitly ask Reacton to render it, and give us the widget
button_widget, render_context = reacton.render_fixed(element)
# mark this panel to be served by the panel server
pn.panel(button_widget).servable()
```

For development/testing purposes, run this script as:

    $ panel serve solara_in_panel.py

Solara apps in Panel do not have support for [routing](/documentation/advanced/understanding/routing)/[multipage](/documentation/advanced/howto/multipage).

## Nginx

If you use Nginx as a (reverse) proxy in front of your Python web server, a minimal
configuration would be:

```
server {
    server_name widgetti.io;
    listen 80
    location / {
            # the local solara server (could be using Starlette/uvicorn)
            proxy_pass http://localhost:8765/;

            proxy_set_header Host $http_host;
            proxy_set_header X-Real-IP $remote_addr;
            proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
            proxy_set_header X-Forwarded-Proto $scheme;

            proxy_http_version 1.1;
            proxy_set_header Upgrade $http_upgrade;
            proxy_set_header Connection "upgrade";
            proxy_read_timeout 86400;
    }

    # If you do not host solara on the root path, you can use the following
    # location /solara/ {
    #        ...
    #        proxy_set_header X-Script-Name /solara;  # informs solara to produce correct urls
    #        ...
    # }
}
```

An alternative to using the `X-Script-Name` header with uvicorn, would be to pass the `--root-path` flag, e.g.:

```
$ SOLARA_APP=sol.py uvicorn --workers 1 --root-path /solara -b 0.0.0.0:8765 solara.server.starlette:app
```

Prefer setting `SOLARA_ROOT_PATH` (or `--root-path` for uvicorn) when the subpath is fixed.
Set `SOLARA_ROOT_PATH=""` when the app runs at the domain root so Solara ignores `Script-Name` and `X-Script-Name` headers.
When `SOLARA_ROOT_PATH` and ASGI `root_path` are unset, Solara reads `X-Script-Name` or `Script-Name` per request and per session and never stores the value process-wide.
Make sure your reverse proxy sends the header on the websocket request too, not only on the HTML request.
Solara accepts only plain absolute paths that start with one `/` and ignores other values.
Set `SOLARA_ROOT_PATH` if code running outside a request or kernel session needs the prefix.

In the case of an [OAuth setup](https://solara.dev/documentation/advanced/enterprise/oauth) it is important to make sure that the `X-Forwarded-Proto` and `Host` headers are forwarded correctly.
If you are running uvicorn (the default if you use `solara run ...`) you will need to configure uvicorn to trust these headers using e.g.:

```bash
export UVICORN_PROXY_HEADERS=1  # only needed for uvicorn < 0.10, since it is the default after 0.10
export FORWARDED_ALLOW_IPS = "127.0.0.1"  # 127.0.0.1 is the default, replace this by the ip of the proxy server
```

Make sure you replace the IP with the correct IP of the reverse proxy server (instead of `127.0.0.1`). If you are sure that only the reverse proxy can reach the solara server, you can consider
setting `FORWARDED_ALLOW_IPS="*"`.

### Check the deployment in a browser

Open the URL your users will visit, including its path prefix, in a fresh browser profile. For a public staging deployment, a [separate browser desktop](https://cloudbrowser.tv/browser-in-browser) can run the same check from outside the host. In the counter example above, wait for `Clicked: 0`, click it once, and check that the label changes to `Clicked: 1`. This exercises a round trip to the kernel.

The initial page can return HTTP 200 before the websocket connects. If the counter does not load or update, open the browser's Network panel and check whether the websocket connects at the expected public host and path.

## Allowed origins

A browser page opens a websocket to the Solara server to talk to the kernel.
The browser sends the origin of that page (for example `https://app.example.com`) in the `Origin` header.
Solara only accepts the kernel websocket when this origin is the app's own origin.
This makes sure that only the app's own pages can use the user's session.

Solara compares the `Origin` header against the request's `Host` and `X-Forwarded-Host` headers (including `X-Forwarded-Port` when present).
When the app is served over HTTPS (`wss`/`https`, `X-Forwarded-Proto: https`, or an `https://` `SOLARA_BASE_URL`), Solara refuses plain `http://` origins.
An `https://` origin still passes on a plain `ws://` backend connection when TLS ends at your reverse proxy.
When you set `SOLARA_BASE_URL`, Solara also accepts the origin of that URL.
A client that sends no `Origin` header, such as a script that is not a browser, is accepted.

Set `SOLARA_BASE_URL` or `SOLARA_ALLOWED_ORIGINS` (comma-separated list of extra origins) when:

 * Your reverse proxy rewrites `Host` and does not send `X-Forwarded-Host`.
 * For Nginx, the example above keeps the `Host` header and port (`proxy_set_header Host $http_host;`), so it needs no change.
   If you use `proxy_set_header Host $host;` on a non-default port, send the public port that the browser uses in `X-Forwarded-Port`.
   `$server_port` is wrong when Nginx listens on another port than the public one, such as behind a Docker port mapping or another proxy.
   In that case, pass the browser's host with `proxy_set_header Host $http_host;`, or set `SOLARA_BASE_URL` or `SOLARA_ALLOWED_ORIGINS`.
 * For Apache `ProxyPass`, either enable `ProxyPreserveHost On` or rely on Apache's default `X-Forwarded-Host` header (which Solara checks automatically).
 * A page on another origin opens the app's websocket.

```bash
export SOLARA_ALLOWED_ORIGINS="https://app.example.com,https://dashboard.example.com"
```

An origin is `scheme://host[:port]`, without a path.

The value `*` turns the check off, and the kernel websocket then accepts connections started by any website.
Solara logs a warning when `*` is set.

When Solara refuses a websocket, it logs a warning with the origin and the host.
`solara run` shows these log lines only with `--log-level=warning`.
The first refusal also prints a Python warning that names both settings, at any log level.
The browser then shows a websocket error, and the app does not load.

Embedding the app in an [iframe](/documentation/advanced/howto/embed) needs no change.
The page inside the iframe comes from the Solara server, so its websocket has the app's own origin.

## HTTPS

Solara does not support running in HTTPS (secure) mode directly. You can use a reverse proxy like Nginx, Traefik or Caddy to handle HTTPS for you.

However, when running solara via uvicorn, it is possible to run uvicorn with HTTPS enabled. For more information, see the uvicorn documentation:
 https://www.uvicorn.org/deployment/#running-with-https


An example command would be:

```
$ SOLARA_APP=sol.py uvicorn --host 0.0.0.0 --port 8765 solara.server.starlette:app --ssl-keyfile=./key.pem --ssl-certfile=./cert.pem
```

## Docker

There is nothing special about running Solara in Docker. The only things you probably need to change is the interface the server binds to.
Solara by default binds to localhost, so that it is not accessible from the outside world. Apart from that localhost (or `::1` in case of IPv6)
might not be available, you probably want the outside world to see your Solara app. For that, you can use `--host=0.0.0.0` or `--host=::` option to bind to all interfaces.

Your Dockerfile could look like:

```Dockerfile
FROM ....

...
CMD ["solara", "run", "sol.py", "--host=0.0.0.0", "--production"]

```

For a complete example, you can take a look at:
  * [https://huggingface.co/spaces/solara-dev/template](https://huggingface.co/spaces/solara-dev/template)
  * [https://huggingface.co/spaces/giswqs/solara-template/tree/main](https://huggingface.co/spaces/giswqs/solara-template/tree/main)
  * [https://github.com/opengeos/solara-template](https://github.com/opengeos/solara-template)

## HTTP compression and caching

The Solara server compresses HTTP responses larger than 1KB. This matters
in production: without compression, every cold page load downloads about 4x more
bytes than needed.

The server compresses each static file (the JavaScript and CSS bundles, also through
the CDN proxy) only once per process, and keeps the result in a 64MB memory cache.
It uses gzip by default. It uses brotli, which gives smaller files, when the browser
accepts it and the `brotli` package is installed. Brotli is opt-in: install it with
`pip install "solara[brotli]"` (or `pip install "solara-server[brotli]"`).
These responses have `Vary: Accept-Encoding` and a weak `ETag` (`W/"..."`),
because the compressed bytes differ from the file. Static files over 8MB, files
with a suffix that `solara/server/compress.py` does not list (such as images), and
all other responses get gzip on each request.

Both entrypoints (`solara.server.starlette.app` and `solara.server.fastapi.app`)
apply the same middleware stack, so this also holds when you embed Solara in your
own Starlette or FastAPI application by mounting one of these apps.

When a fronting proxy should do the compressing instead (nginx `gzip on`, Caddy
`encode zstd gzip` — often faster, and zstd compresses better), turn the built-in
compression off:

```bash
SOLARA_SERVER_HTTP_GZIP=false solara run sol.py --production
```

### Asset proxy in production

By default, Solara proxies npm assets under `/_solara/cdn/` and caches fetched files on disk up to `SOLARA_ASSETS_PROXY_CACHE_MAX_SIZE` (default `256MB`) with a per-file limit of `SOLARA_ASSETS_PROXY_CACHE_MAX_FILE_SIZE` (default `50MB`).
Because any visitor can request npm paths through the proxy, choose one of these two setups for production:

1. **Preinstalled local-only proxy (recommended):** Install `solara[assets]` and set `SOLARA_ASSETS_PROXY_LOCAL_ONLY=true`.
   ```bash
   pip install "solara[assets]"
   SOLARA_ASSETS_PROXY_LOCAL_ONLY=true solara run sol.py --production
   ```
   The browser loads assets from your server's own origin without contacting jsDelivr.
   The server serves only preinstalled `solara[assets]` files and files already in `proxy_cache_dir`, never fetches from the internet, and returns HTTP 404 for any missing path.
   If your app uses third-party widget assets that are not included in `solara[assets]`, populate `proxy_cache_dir` first (for example by running the app once with local-only mode off and copying that cache directory into your deployment) so those assets do not return 404.
   This also works when `proxy_cache_dir` is on a read-only filesystem.
2. **Disable the proxy:** Set `SOLARA_ASSETS_PROXY=false`.
   ```bash
   SOLARA_ASSETS_PROXY=false solara run sol.py --production
   ```
   The server does not mount `/_solara/cdn/` and does not serve files from `solara[assets]`.
   The browser loads all CDN assets directly from `SOLARA_ASSETS_CDN` (jsDelivr by default), so users must be able to reach that CDN directly.

### Asset caching

Assets served under `/_solara/cdn/` (the CDN proxy, on by default in production)
are marked `Cache-Control: public, max-age=31536000, immutable` **when their path
pins an exact package version**, e.g.
`/_solara/cdn/@widgetti/solara-vuetify-app@10.1.1/dist/solara-vuetify-app8.min.js`.

This is safe by construction:

- npm forbids republishing a version, so the content behind an exact-version url
  can never change at the origin.
- every url Solara itself generates through the proxy pins an exact version, and
  upgrading Solara changes that version — a new url, so browsers fetch the new
  file. There is nothing to invalidate manually.
- urls with a semver *range* (e.g. `pkg@^1/index.js`, only possible when
  user code constructs such a url) are resolved by the CDN at fetch time and can
  change content under the same url; those are deliberately **not** marked
  immutable.

If you point `SOLARA_ASSETS_CDN` at a custom origin, make sure it follows the same
rule (an exact-version path always returns the same bytes); otherwise browsers may
cache stale files for up to a year.

Other asset routes have their own cache-busting and are unaffected:
`/static/public` (content-hash `?v=` urls), and nbextensions (hash-versioned
query arguments).
