---
title: Require a login before a Solara app starts
description: Use solara.server.guard to let users log in over plain HTTP. Without a login, the server opens no websocket and starts no virtual kernel.
---

# Require a login before the app starts

By default, every visitor of a Solara app gets a websocket and a virtual kernel. This also happens when the first thing your app shows is a login form.

With a guard, your server decides over plain HTTP who gets the app. A visitor who is not logged in gets your login, and costs no websocket, no virtual kernel and no thread for it.

```python
import solara.server
from starlette.requests import HTTPConnection
from starlette.responses import JSONResponse


@solara.server.guard
def require_login(conn: HTTPConnection):
    if is_logged_in(conn.cookies):  # your own function
        return True
    return JSONResponse({"title": "Please log in"}, status_code=401)
```

Solara calls the guard before it serves a page, and before it accepts a websocket:

| The guard | Page | Websocket |
| - | - | - |
| returns `True` | The browser gets the app | Accepted |
| returns a `JSONResponse` | The browser gets the Solara page, which shows your `templates/guard.html` instead of the app | Refused |
| returns another [Starlette response](https://www.starlette.io/responses/), such as a redirect or your own HTML page | The browser gets that response | Refused |
| raises, or returns anything else | The browser gets a 503 | Refused, the browser tries again later |

The guard can be a normal function, which runs in a worker thread, or an `async` function. An app has one guard. Solara does not know how your login works: check a cookie, a header that your proxy sets, or anything else in the request.

## Example with FastAPI

The example has three files:

```
main.py
src/sol.py              your solara app
templates/guard.html    your login
```

The `templates` directory is next to the directory of your app, like the `public` and `assets` directories.

`templates/guard.html` sets `solara.guardComponent` to a Vue component. It gets the content of the `JSONResponse` as `data`, and can use Vuetify. After the login, `solara.start()` opens the websocket and starts the app, without loading the page again.

```html
{% raw %}
<script>
solara.guardComponent = {
    props: ["data"],
    data() { return {password: "", error: "", busy: false}; },
    methods: {
        async login() {
            this.busy = true;
            try {
                const response = await fetch("/login", {method: "POST", body: this.password});
                if (response.ok) {
                    solara.start();
                } else {
                    this.error = "Wrong password";
                }
            } catch {
                this.error = "Could not reach the server";
            } finally {
                this.busy = false;
            }
        },
    },
    template: `
        <v-container>
            <h1>{{ data.title }}</h1>
            <form @submit.prevent="login">
                <v-text-field v-model="password" type="password" label="Password" :error-messages="error"></v-text-field>
                <v-btn type="submit" color="primary" :disabled="busy">Log in</v-btn>
            </form>
        </v-container>
    `,
};
</script>
{% endraw %}
```

Solara renders this file with Jinja. The `raw` block is there because Jinja and Vue both use double curly braces.

You can also use the `.vue` files of your app, the same files that you use with [`solara.component_vue`](/documentation/api/utilities/component_vue). `resources.include_vue` puts the file in the page as a Vue component. The path is relative to the directory of your app:

```html
<script>
const LoginButton = {{ resources.include_vue("login-button.vue") }};
solara.guardComponent = {
    mixins: [{{ resources.include_vue("login.vue") }}],
    components: {LoginButton},
};
</script>
```

```python
# save as main.py, and run with: PASSWORD=... uvicorn main:app
import os
import secrets

os.environ["SOLARA_APP"] = "src/sol.py"  # your solara app

import solara.server
import solara.server.starlette
from fastapi import FastAPI, Request, Response
from starlette.requests import HTTPConnection
from starlette.responses import JSONResponse

PASSWORD = os.environ["PASSWORD"]
if not PASSWORD:
    raise ValueError("the password should not be empty")
logins = set()  # use a database when you have more than one server process


@solara.server.guard
def require_login(conn: HTTPConnection):
    if conn.cookies.get("login") in logins:
        return True
    return JSONResponse({"title": "Please log in"}, status_code=401)


app = FastAPI()


@app.post("/login")
async def login(request: Request):
    if not secrets.compare_digest(await request.body(), PASSWORD.encode()):
        return Response(status_code=401)
    login_id = secrets.token_urlsafe()
    logins.add(login_id)
    response = Response()
    # secure needs https (or localhost, but not in every browser)
    response.set_cookie("login", login_id, httponly=True, secure=True)
    solara.server.starlette.renew_session(request, response)  # see below
    return response


@app.post("/logout")
def logout(request: Request):
    logins.discard(request.cookies.get("login"))
    return Response()


app.mount("/", app=solara.server.starlette.app)
```

To log out from the Solara app, let the browser call `/logout` and reload the page.

## Rules for a guard

- Everything in the `JSONResponse` is public.
- Base the decision on who the visitor is, not on the url. The page and its websocket have different urls, and both have to get the same answer.
- Use a short timeout when the guard calls a database or another service.
- Call `renew_session` when a user logs in. It gives the browser a new Solara session. Otherwise, when two users share a browser, an old tab of the first user can continue after the second user logs in.
- When a login ends, the browser notices the next time the websocket reconnects. An open websocket stays open. If you need to stop the app directly, also check the login in your app.

When a login has ended and the websocket reconnects, the browser shows a dialog that asks to refresh the page. Set the environment variable `SOLARA_THEME_FORCE_REFRESH=1` to refresh without asking.

## Limitations

- The guard is separate from [OAuth in solara-enterprise](/documentation/advanced/enterprise/oauth). If you use both, the guard runs first. With `SOLARA_OAUTH_PRIVATE`, the guard cannot return a `JSONResponse`.
- The guard needs the Starlette server, which is the default. With Flask, Solara raises an error when there is a guard.
- Static files, such as JavaScript and the files in your `public` directory, do not go through the guard.
- [Static site generation](/documentation/advanced/reference/static-site-generation) does not work together with a guard.
